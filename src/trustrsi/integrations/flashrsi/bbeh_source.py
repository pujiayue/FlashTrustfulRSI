"""Retry an unexecuted malformed BBEH tool reply at its original native boundary."""

from collections import defaultdict
from dataclasses import replace
import json
from pathlib import Path

from trustrsi.core.results import content_digest
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.evidence.source_call_prior import CompletedNativeChatPrefix

from .balance_source import ChatBalanceTail, _ENDPOINT, _read


class BBehOpenClawInvalidTool(ChatBalanceTail):
    """Keep the original development recipe, completed decisions and paid usage."""

    invocation = "source-000006"

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        old = _read(manifest)
        state = _read(self.source / "status.json")
        if (
            set(binding) != {"directory", "manifest_sha256", "bbeh_openclaw_invalid_tool"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"], old["worker"]["type"])
                != ("bbeh", "arbor", "openclaw", "miniagent")
            or old["scope"] != "development_only" or old["model"] != "deepseek-flash"
            or old["formal_data_used"] is not False or old["runs_formal_eval"] is not False
            or old["image"] != image or old["upstream_commit"] != upstream
            or any(old.get(key) for key in ("first_source_call", "resume_from", "invocation_prefix", "environments"))
            or state["status"] != "failed" or (self.source / "trust/selection.json").exists()
            or any(old.get(key) != value for key, value in recipe.items() if key != "first_source_call")
        ):
            raise ValueError("Expected the unchanged development BBEH source stopped before native selection")

        folder = self.source / "invocations" / self.invocation
        self.inputs, process, result = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
        interrupted = self.invocation + "-0001"
        if (signature(self.inputs) != result["input_sha256"] or result["document"]["status"] != "error"
                or process["inference_calls"] != 1 or process["returncode"]
                or process["wire_errors"] != [{"error_type": "TransportError", "calls": 1}]):
            raise ValueError("The failed BBEH rollout lacks evidence of the rejected first turn")

        provider = self.source / "provider-chat"
        error, request, response = verified_invalid_chat_reply(provider / "deepseek-debug.sqlite3", interrupted)
        tool, = response["message"]["tool_calls"]
        if response["finish_reason"] != "tool_calls" or tool["function"]["name"] != "logic_check":
            raise ValueError("Expected the rejected native BBEH logic check")
        try:
            json.loads(tool["function"]["arguments"])
        except json.JSONDecodeError as malformed:
            if error != f"JSONDecodeError: {malformed}":
                raise ValueError("Recorded rejection differs from the returned malformed arguments") from malformed
        else:
            raise ValueError("The rejected BBEH arguments are valid JSON")

        retained = defaultdict(list)
        for row in settled(self.source, "chat", _ENDPOINT, witnessed_rejection=interrupted):
            name, turn = row[0].rsplit("-", 1)
            if turn != f"{len(retained[name]) + 1:04d}":
                raise ValueError("Native BBEH receipts are out of sequence")
            retained[name].append(row)
        completed = sorted(set(folder.parent.iterdir()) - {folder})
        expected = {f"source-{i:06d}" for i in range(1, 6)} | {f"worker-{i:06d}" for i in range(1, 5)}
        if set(retained) != expected or {path.name for path in completed} != expected:
            raise ValueError("The rejected BBEH tool must follow five source and four worker invocations")
        self.prior = CompletedNativeChatPrefix(self.source, completed, retained)
        usage = ledger_status(provider)
        self.request_count = len(usage["calls"])
        self.input_tokens = usage["accounted_input"]
        self.output_tokens = usage["accounted_output"]
        self.spent = settled_spend(self.source, self.request_count)
        self.per_call_output = old["budget"]["per_call_output"]
        self.position = 0
        self.replies = [(interrupted, request, None, content_digest(request))]

    @staticmethod
    def normalize(request):
        return request

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)
