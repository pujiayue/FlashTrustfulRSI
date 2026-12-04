"""Close a verified OpenClaw source rollout without repeating its tool calls."""

from dataclasses import replace
import json
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.provider import write_json


_PROMPTS = {
    "officeqa_pro": "Return the answer from the retrieved evidence now. Use the required "
                    "<FINAL_ANSWER> tags and finish without calling more tools.",
    "evoagentbench-software-subset": "Use the supplied method and the work already shown. "
                                     "Return only the complete replacement Python method in a code block.",
    "evoagentbench-reasoning-subset": "Use the mathematical work already recorded. Give the final "
                                      "answer in the format requested by the problem and stop using tools.",
    "aime": r"Return the final integer in the required \boxed{...} format. Finish without using tools.",
    "livemathbench": "Give the mathematical answer in the format requested by the original problem. "
                     "Finish without using tools.",
}
_COMBINATIONS = {
    ("officeqa_pro", "evo_harness"): 48,
    ("evoagentbench-software-subset", "ace"): 24,
    ("evoagentbench-software-subset", "gepa"): 24,
    ("evoagentbench-software-subset", "skillopt"): 64,
    ("evoagentbench-reasoning-subset", "adas"): 48,
    ("evoagentbench-reasoning-subset", "gepa"): 48,
    ("aime", "rrsi"): 32,
    ("livemathbench", "evoprompt"): 32,
}
_CHAT = "https://api.deepseek.com/chat/completions"


def _read(file):
    return json.loads(file.read_bytes())


def _last_tool_messages(document, answer, iteration):
    choice, = answer["choices"]
    assistant = choice["message"]
    calls = assistant.get("tool_calls")
    events = [row for row in document["messages"] if row.get("iteration") == iteration]
    starts = [row for row in events if row["type"] == "tool_start"]
    results = [row for row in events if row["type"] == "tool_end"]
    if (
        choice["finish_reason"] != "tool_calls" or not calls
        or len(starts) != len(calls) or len(results) != len(calls)
        or any(start["id"] != call["id"] or start["name"] != call["function"]["name"]
               or start["arguments"] != json.loads(call["function"]["arguments"])
               or end["id"] != call["id"] or end["name"] != start["name"]
               or not isinstance(end["result"].get("output"), str) or end["result"].get("attachments")
               for start, call, end in zip(starts, calls, results, strict=True))
    ):
        raise ValueError("The last OpenClaw tool responses do not match the sealed provider turn")
    return [
        {"role": "assistant", "content": assistant.get("content"), "tool_calls": calls},
        *({"role": "tool", "tool_call_id": row["id"], "content": row["result"]["output"]}
          for row in results),
    ]


def _deadline_tool_messages(answer, expected_names=("exec",)):
    choice, = answer["choices"]
    assistant = choice["message"]
    calls = assistant.get("tool_calls") or ()
    if (choice["finish_reason"] != "tool_calls"
            or tuple(call["function"]["name"] for call in calls) != expected_names
            or len({call["id"] for call in calls}) != len(calls)):
        raise ValueError("The deadline must follow the recorded OpenClaw tool requests")
    return [
        {"role": "assistant", "content": assistant.get("content"), "tool_calls": calls},
        *({"role": "tool", "tool_call_id": call["id"],
           "content": "No tool result was recorded. The containing sandbox reached its wall-clock deadline."}
          for call in calls),
    ]


class OpenClawTurnFinalizer:
    """Reuse the full source context and request only the missing final answer."""

    def __init__(self, binding, recipe, image, upstream, *, ancestors=()):
        run = Path(binding["directory"]).resolve()
        if run in ancestors:
            raise ValueError("Cyclic OpenClaw continuation")
        manifest = run / "manifest.json"
        old = _read(manifest)
        source = old["source"]["name"]
        max_turns = _COMBINATIONS.get((source, old["algorithm"]["name"]))
        stop = _read(run / "status.json")
        previous_binding = old.get("first_source_call")
        deadline = binding.get("observed_deadline_call")
        folders = sorted((run / "invocations").iterdir())
        if not folders:
            raise ValueError("The original OpenClaw run has no recorded invocation")
        self.invocation = folders[-1].name
        folder = folders[-1]
        prior_llm = old["worker"]["type"] == "llm"
        aime_deadline = (source == "aime" and old["algorithm"]["name"] == "rrsi"
                         and old["worker"]["type"] == "miniagent" and deadline is not None)
        can_reuse_source_prefix = prior_llm or aime_deadline
        allowed = {"directory", "manifest_sha256", "openclaw_turn_limit"}
        limit_error = f"Native trajectory failed: OpenClaw reached max_iterations={max_turns}"
        if deadline is not None:
            allowed.add("observed_deadline_call")
            limit_error = "Container runtime deadline exceeded"
        if (
            set(binding) != allowed
            or digest(manifest) != binding["manifest_sha256"]
            or max_turns is None or old["harness"] != "openclaw"
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["upstream_commit"] != upstream or old["image"] != image
            or old["target"]["max_turns"] != max_turns or old.get("invocation_prefix")
            or (run / "trust/selection.json").exists()
            or (len(folders) != 1 and not can_reuse_source_prefix)
            or [p.name for p in folders] != [f"source-{i:06d}" for i in range(1, len(folders) + 1)]
            or (previous_binding is not None and (
                not can_reuse_source_prefix or not previous_binding.get("openclaw_turn_limit")))
            or stop["status"] != "failed"
            or stop["error"] != limit_error
            or any(old.get(key) != value for key, value in recipe.items() if key != "first_source_call")
        ):
            raise ValueError("Expected the unchanged OpenClaw development recipe stopped at its recorded limit")
        self.inputs = _read(folder / "input.json")
        receipts = tuple(settled(run, "chat", _CHAT))
        if aime_deadline and any(not row[0].startswith("source-") for row in receipts):
            raise ValueError("The interrupted AIME run already executed a worker")
        calls = [row for row in receipts if row[0].startswith(self.invocation + "-")]
        if (
            not calls
            or [row[0] for row in calls] != [f"{self.invocation}-{i:04d}" for i in range(1, len(calls) + 1)]
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in calls)
        ):
            raise ValueError("Expected contiguous settled OpenClaw calls preceding the interruption")
        _, last, answer, *_ = calls[-1]
        if deadline is None:
            process, result = (_read(folder / file) for file in ("process.json", "result.json"))
            doc = result["document"]
            if (
                signature(self.inputs) != result["input_sha256"] or len(calls) != max_turns
                or process["returncode"] or process["wire_errors"] or process["inference_calls"] != max_turns
                or doc["status"] != "error" or doc["error_message"] != f"OpenClaw reached max_iterations={max_turns}"
                or doc["messages"][-1].get("type") != "agent_end" or doc["messages"][-1].get("iterations") != max_turns
            ):
                raise ValueError("Expected the sealed native OpenClaw turn-limit transcript")
            tool_messages = _last_tool_messages(doc, answer, max_turns - 1)
            termination = {"native_result_sha256": digest(folder / "result.json")}
        else:
            if ((source != "livemathbench" and not aime_deadline) or not previous_binding or deadline != calls[-1][0]
                    or len(calls) >= max_turns or self.inputs.get("editing")
                    or any((folder / path).exists() for path in ("process.json", "result.json"))):
                raise ValueError("Expected the isolated deadline without a recorded tool result")
            tool_messages = _deadline_tool_messages(answer, ("write", "exec") if aime_deadline else ("exec",))
            termination = {"deadline_status_sha256": digest(run / "status.json"),
                           "deadline_input_sha256": digest(folder / "input.json"),
                           "tool_result_observed": False}
        messages = [*last["messages"], *tool_messages,
                    {"role": "user", "content": _PROMPTS[source]}]
        self.final = {**last, "messages": messages, "tool_choice": "none"}
        ledger = ledger_status(run / "provider-chat")
        self.source = run
        self.request_count = len(receipts)
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.first = calls[0][1]
        self.seal = {"source": str(run), **termination,
                     "archived_requests": [{"call_id": row[0], "sha256": row[5]} for row in calls]}
        self.first_missing = f"{self.invocation}-{len(calls) + 1:04d}"
        self.used = False
        self.prior = None
        previous = None
        if previous_binding:
            previous = OpenClawTurnFinalizer(
                previous_binding, {**recipe, "first_source_call": previous_binding},
                image, upstream, ancestors=(*ancestors, run),
            )
            if previous.invocation >= self.invocation:
                raise ValueError("OpenClaw did not reach a later native source episode")
        self.source_judges = None
        if source == "livemathbench":
            from .livemath_receipts import LiveMathSourceJudges

            if old["environments"] != [{"name": "livemathbench-native-runtime"}] or bool(previous) != (deadline is not None):
                raise ValueError("Expected an original LiveMathBench source with a separate judge")
            self.source_judges = LiveMathSourceJudges(run, previous.source_judges if previous else None)
            self.seal["archived_judges"] = [{"call_id": row[0], "sha256": row[5]} for row in self.source_judges.local]
        self.spent = settled_spend(run, self.request_count + len(self.seal.get("archived_judges", ())))
        if previous:
            self.request_count += previous.request_count
            self.spent += previous.spent
            self.input_tokens += previous.input_tokens
            self.output_tokens += previous.output_tokens
        if len(folders) > 1:
            earlier = [row for row in receipts if not row[0].startswith(self.invocation + "-")]
            self.prior = _CompletedOpenClawSource(run, previous, folders[:-1], earlier)
        elif len(receipts) != len(calls):
            raise ValueError("The original OpenClaw prefix contains unrelated provider calls")

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, directory, payload, invoke):
        if self.prior and (self.prior.pending or self.prior.worker_calls):
            raise ValueError("The preceding OpenClaw source and worker history has not been consumed")
        if self.source_judges and self.source_judges.pending:
            raise ValueError("The preceding LiveMathBench judge history has not been consumed")
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if {**payload, "config": config} != self.inputs:
            raise ValueError("The resumed OpenClaw task or snapshot changed")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.used or protocol != "chat" or request_id != f"{self.invocation}-0001" or actual != self.first:
                raise ValueError("The resumed OpenClaw request differs from its original first turn")
            self.used = True
            write_json(directory / "continued-openclaw-source.json", {
                **self.seal, "first_missing_request": self.first_missing, "native_first_call": request_id,
            })
            return invoke(protocol, self.final, request_id=self.first_missing)

        return finish


class _CompletedOpenClawSource(InvocationPrefix):
    """Keep earlier native source answers and the corresponding text-worker decisions."""

    def __init__(self, run, previous, completed, receipts):
        self.source = self.history = run
        self.pending, self.extra, self.tails = {}, {}, {}
        self.used, self.restored_turns = set(), set()
        self.worker_calls = {}
        known = set()
        if previous and previous.prior:
            for name, hashes in previous.prior.pending.items():
                origin, path = previous.prior.original_location(name)
                witness = _read(run / "invocations" / name / "reused.json")
                if Path(witness["source"]).resolve() != path or witness["hashes"] != hashes:
                    raise ValueError("The resumed run altered a reused OpenClaw trajectory")
                self.pending[name] = hashes
                self.extra[name] = origin
            self.worker_calls.update(previous.prior.worker_calls)
        for folder in completed:
            name = folder.name
            if name in self.pending:
                continue
            rows = [row for row in receipts if row[0].startswith(name + "-")]
            names = ("input.json", "process.json", "result.json")
            inputs, process, result = (_read(folder / file) for file in names)
            document = result["document"]
            if (
                not rows or signature(inputs) != result["input_sha256"] or document["status"] != "finished"
                or process["returncode"] or process["wire_errors"] or process["inference_calls"] != len(rows)
                or rows[-1][2]["choices"][0]["finish_reason"] != "stop"
                or document["output"] != rows[-1][2]["choices"][0]["message"]["content"]
            ):
                raise ValueError("Missing the completed native OpenClaw source result")
            if previous and name == previous.invocation:
                continuation = _read(folder / "continued-openclaw-source.json")
                expected = {**previous.seal, "first_missing_request": previous.first_missing,
                            "native_first_call": name + "-0001"}
                if len(rows) != 1 or continuation != expected or rows[0][:2] != (previous.first_missing, previous.final):
                    raise ValueError("The earlier OpenClaw answer did not resume the sealed request")
            elif [row[0] for row in rows] != [f"{name}-{i:04d}" for i in range(1, len(rows) + 1)]:
                raise ValueError("Earlier OpenClaw requests are missing or out of sequence")
            self.pending[name] = {key: digest(folder / key) for key in names}
            known.update(row[0] for row in rows)
        for key, request, answer, *_ in receipts:
            if key in known:
                continue
            if key != f"text-worker-{len(self.worker_calls) + 1:08d}":
                raise ValueError("Unexpected worker request in the OpenClaw continuation history")
            self.worker_calls[key] = request, answer
        self.worker_ids = frozenset(self.worker_calls)

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_calls, self.worker_ids)

    def verify_history(self, directory):
        if self.worker_calls:
            raise ValueError("Some original OpenClaw worker responses were not consumed")
        super().verify_history(directory)
