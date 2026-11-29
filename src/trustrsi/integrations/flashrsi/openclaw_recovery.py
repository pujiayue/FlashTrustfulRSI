"""Close a verified OpenClaw source rollout without repeating its tool calls."""

from dataclasses import replace
import json
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json


_PROMPTS = {
    "officeqa_pro": "Return the answer from the retrieved evidence now. Use the required "
                    "<FINAL_ANSWER> tags and finish without calling more tools.",
    "evoagentbench-software-subset": "Use the supplied method and the work already shown. "
                                     "Return only the complete replacement Python method in a code block.",
}
_COMBINATIONS = {
    ("officeqa_pro", "evo_harness"): 48,
    ("evoagentbench-software-subset", "ace"): 24,
    ("evoagentbench-software-subset", "gepa"): 24,
}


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


class OpenClawTurnFinalizer:
    """Reuse the full source context and request only the missing final answer."""

    invocation = "source-000001"
    prior = None

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        source = old["source"]["name"]
        max_turns = _COMBINATIONS.get((source, old["algorithm"]["name"]))
        stop = _read(run / "status.json")
        folder = run / "invocations" / self.invocation
        if (
            set(binding) != {"directory", "manifest_sha256", "openclaw_turn_limit"}
            or digest(manifest) != binding["manifest_sha256"]
            or max_turns is None or old["harness"] != "openclaw"
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["upstream_commit"] != upstream or old["image"] != image
            or old["target"]["max_turns"] != max_turns or old.get("first_source_call") or old.get("invocation_prefix")
            or (run / "trust/selection.json").exists() or set(folder.parent.iterdir()) != {folder}
            or stop["status"] != "failed" or stop["error"] != f"Native trajectory failed: OpenClaw reached max_iterations={max_turns}"
            or any(old.get(key) != value for key, value in recipe.items() if key != "first_source_call")
        ):
            raise ValueError("Expected the unchanged OpenClaw development recipe stopped at its first rollout")
        self.inputs, process, result = (_read(folder / file) for file in ("input.json", "process.json", "result.json"))
        doc = result["document"]
        calls = tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
        if (
            signature(self.inputs) != result["input_sha256"]
            or process["returncode"] or process["wire_errors"] or process["inference_calls"] != max_turns
            or doc["status"] != "error" or doc["error_message"] != f"OpenClaw reached max_iterations={max_turns}"
            or doc["messages"][-1].get("type") != "agent_end" or doc["messages"][-1].get("iterations") != max_turns
            or [row[0] for row in calls] != [f"{self.invocation}-{i:04d}" for i in range(1, max_turns + 1)]
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in calls)
        ):
            raise ValueError("Expected all settled OpenClaw calls preceding the turn limit")
        _, last, answer, *_ = calls[-1]
        messages = [*last["messages"], *_last_tool_messages(doc, answer, max_turns - 1),
                    {"role": "user", "content": _PROMPTS[source]}]
        self.final = {**last, "messages": messages, "tool_choice": "none"}
        ledger = ledger_status(run / "provider-chat")
        self.request_count = len(calls)
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.spent = settled_spend(run, self.request_count)
        self.first = calls[0][1]
        self.seal = {"source": str(run), "native_result_sha256": digest(folder / "result.json"),
                     "archived_requests": [{"call_id": row[0], "sha256": row[5]} for row in calls]}
        self.first_missing = f"{self.invocation}-{max_turns + 1:04d}"
        self.used = False

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, directory, payload, invoke):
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
