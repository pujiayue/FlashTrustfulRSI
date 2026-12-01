"""Continue a sealed MiniAgent reasoning source run after a truncated answer."""

from collections import defaultdict
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport, verified_invalid_chat_reply
from trustrsi.provider import write_json

from .balance_source import _ENDPOINT, _read


class _TruncatedAnswer:
    def __init__(self, call, request, max_turns, *, prior=None):
        self.call = call
        self.request = request
        self.remaining = max_turns
        self.prior = prior
        self.replayed = None
        self.dispatched = False

    def bind(self, invoke, output):
        def retry(protocol, body, request_id=None):
            original = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.prior is not None and self.replayed is None:
                name, request, reply, _, _, checksum = self.prior
                if protocol != "chat" or request_id != name or original != request:
                    raise ValueError("The preceding MiniAgent read differs from its sealed receipt")
                self.replayed = {"call_id": name, "request_sha256": checksum}
                return reply
            if (self.dispatched or protocol != "chat" or request_id != self.call or original != self.request):
                raise ValueError("The next MiniAgent request differs from its truncated receipt")
            instruction = {"role": "user", "content":
                           "Give a concise mathematics solution and the requested final answer. Do not use tools."}
            response = invoke(protocol, {**body, "max_tokens": min(body["max_tokens"], 16384),
                                         "messages": [*body["messages"], instruction], "tool_choice": "none"},
                              request_id=request_id)
            self.dispatched = True
            write_json(output / "reasoning-answer-retry.json", {
                "original_call": self.call, "model": "deepseek-flash", "tool_choice": "none",
                "reused_previous_call": self.replayed,
            })
            return response

        return retry


class ReasoningGepaMiniAgentPrefix(InvocationPrefix):
    """Resume GEPA only after six verified source rollouts and three worker replies."""

    invocation = "source-000007"
    history_event_count = 11

    def __init__(self, binding, recipe, image, upstream):
        self.source = self.history = Path(binding["directory"]).resolve()
        self.manifest_sha256 = binding["manifest_sha256"]
        manifest = self.source / "manifest.json"
        old = _read(manifest)
        status = _read(self.source / "status.json")
        if (
            set(binding) != {"directory", "manifest_sha256", "reasoning_gepa_miniagent_prefix"}
            or digest(manifest) != binding["manifest_sha256"] or old["upstream_commit"] != upstream
            or old["image"] != image or old["model"] != "deepseek-flash"
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != ("evoagentbench-reasoning-subset", "gepa", "miniagent")
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["worker"]["type"] != "llm" or old.get("environments")
            or any(old.get(key) for key in ("resume_from", "invocation_prefix", "first_source_call", "frozen"))
            or status["status"] != "failed" or status["error"] != "Incomplete official inference receipts"
            or any(old.get(key) != value for key, value in recipe.items() if key != "invocation_prefix")
        ):
            raise ValueError("Expected the original GEPA MiniAgent reasoning interruption")

        call = self.invocation + "-0001"
        ledger_dir = self.source / "provider-chat"
        output_limit = old["budget"]["per_call_output"]
        self.interrupted_input, interrupted_request = self._verify_truncation(call, 1, output_limit)

        self.pending, self.extra = {}, {}
        self.used, self.restored_turns = set(), set()
        targets, self.workers = defaultdict(list), {}
        for name, request, response, *_ in settled(
            self.source, "chat", _ENDPOINT, witnessed_rejection=call, through_rejection=True
        ):
            if name.startswith("source-"):
                targets[name.rsplit("-", 1)[0]].append((name, response))
            elif name == f"text-worker-{len(self.workers) + 1:08d}":
                self.workers[name] = request, response
            else:
                raise ValueError("Unexpected native request before the GEPA interruption")
        self.worker_ids = frozenset(self.workers)
        if len(self.workers) != 3 or set(targets) != {f"source-{i:06d}" for i in range(1, 7)}:
            raise ValueError("Incomplete native GEPA prefix")
        for name, requests in targets.items():
            self.pending[name] = self._verify_source(name, requests)
        self.later_sources, self.later_workers = self._conditional_suffix(call, output_limit)
        self.reused_later_sources, self.reused_later_workers = set(), set()
        self.tail = _TruncatedAnswer(call, interrupted_request, self.interrupted_input["config"]["max_turns"])
        self.tails = {self.invocation: self.tail}
        ledger = ledger_status(ledger_dir)
        self.usage = {"requests": len(ledger["calls"]), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(self.source, self.usage["requests"])
        self.miniagent_prefix = self

    def _verify_truncation(self, call, turn, output_limit):
        invocation = self.source / "invocations" / call.rsplit("-", 1)[0]
        inputs, process, result = (_read(invocation / name) for name in ("input.json", "process.json", "result.json"))
        native = result["document"]["native_result"]
        rejection = verified_invalid_chat_reply(self.source / "provider-chat/deepseek-debug.sqlite3", call)
        if (
            rejection is None or rejection[0] != "ValueError: Empty or truncated completion"
            or rejection[2]["finish_reason"] != "length" or rejection[2]["message"].get("tool_calls")
            or rejection[1]["max_tokens"] != output_limit
            or signature(inputs) != result["input_sha256"] or inputs["editing"] or inputs.get("environment") is not None
            or process["returncode"] or process["inference_calls"] != turn
            or not native["stop_reason"].startswith("llm_error:") or native["messages"] != rejection[1]["messages"]
        ):
            raise ValueError("Missing the witnessed GEPA truncation")
        return inputs, rejection[1]

    def _verify_source(self, name, requests):
        invocation = self.source / "invocations" / name
        names = ("input.json", "process.json", "result.json")
        original, process, result = (_read(invocation / file) for file in names)
        native = result["document"]["native_result"]
        final, = requests[-1][1]["choices"]
        if (
            signature(original) != result["input_sha256"] or original["editing"]
            or native["stop_reason"] != "completed" or process["returncode"]
            or process["inference_calls"] != len(requests)
            or [row[0] for row in requests] != [f"{name}-{i:04d}" for i in range(1, len(requests) + 1)]
            or final["finish_reason"] != "stop" or final["message"]["content"] != native["answer"]
        ):
            raise ValueError("Archived MiniAgent rollout differs from its official final reply")
        return {file: digest(invocation / file) for file in names}

    def _conditional_suffix(self, first, output_limit):
        second = "source-000010-0002"
        self.later_interrupted_input, next_request = self._verify_truncation(second, 2, output_limit)
        candidates = {f"source-{i:06d}" for i in (8, 9, 11)}
        targets, workers = defaultdict(list), {}
        prior = None
        for row in settled(self.source, "chat", _ENDPOINT, witnessed_rejection=(first, second)):
            name, request, response, *_ = row
            invocation = name.rsplit("-", 1)[0]
            if invocation in candidates:
                targets[invocation].append((name, response))
            elif name in ("text-worker-00000004", "text-worker-00000005"):
                workers[name] = request, response
            elif name == "source-000010-0001":
                prior = row
        if set(targets) != candidates or len(workers) != 2 or prior is None:
            raise ValueError("Missing conditional GEPA suffix receipts")
        choice, = prior[2]["choices"]
        tool, = choice["message"]["tool_calls"]
        history = next_request["messages"]
        if (
            choice["finish_reason"] != "tool_calls" or tool["function"]["name"] != "list_files"
            or json.loads(tool["function"]["arguments"]) != {}
            or history[:-2] != prior[1]["messages"] or history[-2].get("tool_calls") != [tool]
            or history[-1].get("role") != "tool" or history[-1].get("tool_call_id") != tool["id"]
        ):
            raise ValueError("Expected the archived read-only MiniAgent file listing")
        self.later_tail = _TruncatedAnswer(second, next_request,
                                          self.later_interrupted_input["config"]["max_turns"], prior=prior)
        return {name: self._verify_source(name, rows) for name, rows in targets.items()}, workers

    @staticmethod
    def bind(runtime):
        return runtime

    def audit_archive(self, audit, benchmark):
        from .reasoning_audit import ReasoningAuditArchive

        return ReasoningAuditArchive(self.source, self.manifest_sha256, audit.name, benchmark)

    def take(self, output, payload):
        if output.name == self.invocation:
            expected = self.interrupted_input
            config = {**payload["config"], "source_dir": expected["config"]["source_dir"]}
            if self.pending or self.workers or {**payload, "config": config} != expected:
                raise ValueError("The first missing GEPA rollout changed task, snapshot, or prior history")
        if self.tail.dispatched and (files := self.later_sources.get(output.name)):
            original = self.source / "invocations" / output.name / "input.json"
            if digest(original) != files["input.json"]:
                raise ValueError("Archived later GEPA invocation changed")
            expected = _read(original)
            config = {**payload["config"], "source_dir": expected["config"]["source_dir"]}
            if {**payload, "config": config} == expected:
                self.pending[output.name] = files
                self.reused_later_sources.add(output.name)
        if self.tail.dispatched and output.name == self.later_tail.call.rsplit("-", 1)[0]:
            expected = self.later_interrupted_input
            config = {**payload["config"], "source_dir": expected["config"]["source_dir"]}
            if {**payload, "config": config} == expected:
                self.tails[output.name] = self.later_tail
        return super().take(output, payload)

    def worker_transport(self, provider):
        def continued(protocol, body, request_id=None):
            if request_id in self.reused_later_workers:
                raise ValueError("Duplicate GEPA worker receipt")
            if self.tail.dispatched and protocol == "chat" and request_id in self.later_workers:
                request, response = self.later_workers[request_id]
                if {"stream": False, "thinking": {"type": "disabled"}, **body} == request:
                    self.reused_later_workers.add(request_id)
                    return response
            return provider.invoke(protocol, body, request_id=request_id)

        fallback = SimpleNamespace(budget=provider.budget, invoke=continued)
        return text_worker_transport(fallback, self.workers, self.worker_ids)

    def verify_history(self, directory):
        if self.workers or any(not tail.dispatched for tail in self.tails.values()):
            raise ValueError("The native GEPA continuation left its interruption unresolved")
        super().verify_history(directory)
        write_json(directory / "continued-conditional-reuse.json", {
            "source": str(self.source), "matching_rollouts": sorted(self.reused_later_sources),
            "matching_workers": sorted(self.reused_later_workers),
            "matching_partial_read": self.later_tail.replayed,
        })
