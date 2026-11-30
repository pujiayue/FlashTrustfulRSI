"""Recover a source answer that arrived after the native reasoning client timed out."""

from dataclasses import replace
from pathlib import Path

from trustrsi.evidence.first_source_call import checkout_request
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.evidence.source_call_prior import CompletedChatSource

from .balance_source import ChatBalanceTail, _ENDPOINT, _read
from .runtime.pi_replay import normalize_pi_request


class _ReasoningLateAnswer(ChatBalanceTail):
    invocation = "source-000002"

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        old = _read(manifest)
        status = _read(self.source / "status.json")
        budget = old["budget"]
        invocations = set((self.source / "invocations").iterdir())
        task = self.source / "invocations" / self.invocation
        prior_invocations = invocations - {task}
        required_prefix = {self.source / "invocations/source-000001"}
        if (
            set(binding) != {"directory", "manifest_sha256", self.binding_name}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != ("evoagentbench-reasoning-subset", self.algorithm, self.harness)
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["image"] != image or old["upstream_commit"] != upstream
            or old.get("environments") or old.get("first_source_call") or old.get("invocation_prefix")
            or (self.source / "trust/selection.json").exists()
            or status["status"] != "failed" or status["error"] != f"Native trajectory failed: {self.runtime} runtime failed"
            or task not in invocations or prior_invocations != required_prefix
            or budget["per_call_output"] != 65536 or recipe["budget"] != {**budget, "per_call_output": 16384}
            or any(old.get(k) != v for k, v in recipe.items() if k not in ("first_source_call", "budget"))
        ):
            raise ValueError(f"Expected the witnessed {self.runtime} development timeout")

        self.inputs, proc, result = (_read(task / name) for name in ("input.json", "process.json", "result.json"))
        original = result["document"]
        if (
            signature(self.inputs) != result["input_sha256"] or self.inputs.get("environment") is not None
            or proc["returncode"] != 0 or proc["wire_errors"] or proc["inference_calls"] != 1
            or original["status"] != "error" or original["output"]
            or not 180 <= original["usage"]["wall_seconds"] < 190
        ):
            raise ValueError("Expected a native client timeout before receiving the final answer")

        entries = list(settled(self.source, "chat", _ENDPOINT))
        interrupted = tuple(row for row in entries if row[0].startswith(self.invocation + "-"))
        if len(entries) != len(required_prefix) + 1 or len(interrupted) != 1 or interrupted[0][0] != self.invocation + "-0001":
            raise ValueError("Expected one official archived source reply")
        ident, request, response, _, _, checksum = interrupted[0]
        choice, = response["choices"]
        message = choice["message"]
        if (choice["finish_reason"] != "stop" or message.get("tool_calls") or not message.get("content")):
            raise ValueError("Archived reply must be a complete text answer")
        self.replies = [(ident, self.normalize(request), response, checksum)]
        self.per_call_output = budget["per_call_output"]
        self.new_output_limit = recipe["budget"]["per_call_output"]
        self.request_count = len(entries)
        self.input_tokens = sum(row[3] for row in entries)
        self.output_tokens = sum(row[4] for row in entries)
        self.spent = settled_spend(self.source, self.request_count)
        self.position = 0
        self.prior = _ReasoningRunPrefix(self.source, sorted(prior_invocations), self.invocation, self.new_output_limit)

    def bind(self, output, payload, invoke):
        config = payload["config"]
        archived_llm = self.inputs["config"]["llm"]
        if config["llm"] != {**archived_llm, "max_tokens": self.new_output_limit}:
            raise ValueError("Only the witnessed reasoning output cap may change")
        replay_payload = {**payload, "config": {**config, "llm": archived_llm}}
        replay = super().bind(output, replay_payload, invoke)

        def one_answer(protocol, body, request_id=None):
            cap_key = "max_completion_tokens" if "max_completion_tokens" in body else "max_tokens"
            if self.used or body.get(cap_key) != self.new_output_limit:
                raise ValueError("Expected only the original completed reasoning reply")
            return replay(protocol, {**body, cap_key: self.per_call_output}, request_id=request_id)

        return one_answer

    def remaining_budget(self, budget):
        return replace(
            budget, requests=budget.requests - self.request_count,
            input_tokens=budget.input_tokens - self.input_tokens,
            output_tokens=budget.output_tokens - self.output_tokens,
        )


class _ReasoningRunPrefix(CompletedChatSource):
    def __init__(self, source, prior, interrupted, output_limit):
        super().__init__(source, prior, interrupted, None)
        self.output_limit = output_limit

    def take(self, output, payload):
        if output.name in self.pending:
            config = payload["config"]
            provider = config["llm"]
            if provider["max_tokens"] != self.output_limit:
                raise ValueError("Archived reasoning rollout changed its new output allowance")
            payload = {**payload, "config": {**config, "llm": {**provider, "max_tokens": 65536}}}
        return super().take(output, payload)


class ReasoningArborPiLateAnswer(_ReasoningLateAnswer):
    binding_name = "reasoning_arbor_pi_late_answer"
    algorithm, harness, runtime = "arbor", "pi", "Pi"
    normalize = staticmethod(normalize_pi_request)



class ReasoningRrsiLateAnswer(_ReasoningLateAnswer):
    binding_name = "reasoning_rrsi_late_answer"
    algorithm, harness, runtime = "rrsi", "opencode", "OpenCode"
    normalize = staticmethod(checkout_request)
