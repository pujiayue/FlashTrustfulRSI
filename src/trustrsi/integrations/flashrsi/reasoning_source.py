"""Recover a source answer that arrived after the native reasoning client timed out."""

from collections import defaultdict
from dataclasses import replace
from pathlib import Path

from trustrsi.evidence.first_source_call import checkout_request
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, settled_call_seconds
from trustrsi.evidence.source_call_prior import CompletedChatSource, CompletedNativeChatPrefix

from .balance_source import ChatBalanceTail, _ENDPOINT, _read
from .runtime.pi_replay import normalize_pi_request


class _ReasoningLateAnswer(ChatBalanceTail):
    invocation = "source-000002"
    prior_roles = ("source-000001",)
    output_limit = 16384
    require_late_receipt = False

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        old = _read(manifest)
        status = _read(self.source / "status.json")
        budget = old["budget"]
        invocations = set((self.source / "invocations").iterdir())
        task = self.source / "invocations" / self.invocation
        prior_invocations = invocations - {task}
        required_prefix = {self.source / "invocations" / role for role in self.prior_roles}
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
            or budget["per_call_output"] != 65536
            or recipe["budget"] != {**budget, "per_call_output": self.output_limit}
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
        if len(interrupted) != 1 or interrupted[0][0] != self.invocation + "-0001":
            raise ValueError("Expected one official archived source reply")
        ident, request, response, _, _, checksum = interrupted[0]
        choice, = response["choices"]
        message = choice["message"]
        if (choice["finish_reason"] != "stop" or message.get("tool_calls") or not message.get("content")):
            raise ValueError("Archived reply must be a complete text answer")
        if self.require_late_receipt:
            self.elapsed_seconds = settled_call_seconds(self.source / "provider-chat/deepseek-debug.sqlite3", ident)
            last = next(event["message"] for event in reversed(original["messages"]) if event.get("type") == "turn_end")
            self.original_timeout = self.inputs["config"]["request_timeout"]
            if (not 0 < self.original_timeout <= original["usage"]["wall_seconds"] < self.elapsed_seconds
                    or last.get("stopReason") != "error" or last.get("errorMessage") != "" or last.get("content") != []):
                raise ValueError("The native error must precede the settled official completion")
        self.replies = [(ident, self.normalize(request), response, checksum)]
        self.per_call_output = budget["per_call_output"]
        self.new_output_limit = recipe["budget"]["per_call_output"]
        self.request_count = len(entries)
        self.input_tokens = sum(row[3] for row in entries)
        self.output_tokens = sum(row[4] for row in entries)
        self.spent = settled_spend(self.source, self.request_count)
        self.position = 0
        self.prior = self.archive_prefix(sorted(prior_invocations), entries)

    def archive_prefix(self, prior, entries):
        if len(entries) != len(prior) + 1:
            raise ValueError("Unexpected extra requests in the reasoning source archive")
        if not prior:
            return None
        return _ReasoningRunPrefix(self.source, prior, self.invocation, self.new_output_limit)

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


class _ReasoningPiLateAnswer(_ReasoningLateAnswer):
    harness, runtime = "pi", "Pi"
    output_limit = 65536
    require_late_receipt = True
    normalize = staticmethod(normalize_pi_request)


class ReasoningGepaPiLateAnswer(_ReasoningPiLateAnswer):
    binding_name = "reasoning_gepa_pi_late_answer"
    algorithm = "gepa"
    invocation = "source-000001"
    prior_roles = ()


class ReasoningDarwinXPiLateAnswer(_ReasoningPiLateAnswer):
    binding_name = "reasoning_darwinx_pi_late_answer"
    algorithm = "darwinx"
    prior_roles = ("source-000001", "worker-000001")

    def archive_prefix(self, prior, entries):
        calls = defaultdict(list)
        for row in entries:
            invocation, ordinal = row[0].rsplit("-", 1)
            calls[invocation].append(row)
            if ordinal != f"{len(calls[invocation]):04d}":
                raise ValueError("Original DarwinX replies are not contiguous")
        if set(calls) != {self.invocation, *self.prior_roles}:
            raise ValueError("Unexpected DarwinX invocations in the reasoning ledger")
        previous_answer = calls["source-000001"][-1][2]["choices"][0]["message"]["content"]
        original = _read(self.source / "invocations/source-000001/result.json")["document"]
        worker = self.source / "invocations/worker-000001"
        before = _read(worker / "input.json")["edit_inputs"]
        after = _read(worker / "result.json")["document"]["edited_files"]
        edits = {name: file["mode"] for name, file in after.items() if "data" in file}
        if (original["output"] != previous_answer.strip()
                or edits != {"AGENTS.md": 0o644, ".pi/agent/skills/math-proof-writing/SKILL.md": 0o644}
                or after.keys() != before.keys() | edits.keys()
                or any(file != {"unchanged_sha256": before[name]["sha256"], "mode": before[name]["mode"]}
                       for name, file in after.items() if name not in edits)):
            raise ValueError("DarwinX archive does not match its completed answer and math guidance edits")
        return CompletedNativeChatPrefix(self.source, prior, calls)
