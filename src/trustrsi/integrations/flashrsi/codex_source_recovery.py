"""Resume one native Codex source rollout at its authenticated provider boundary."""

from dataclasses import replace
import json
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest

from .runtime.codex_archive import CodexResponseArchive


def _read(path):
    return json.loads(path.read_bytes())


class CodexSourceOutputContinuation:
    """Rebuild one rejected source call without resubmitting earlier decisions."""

    prior = None
    invocation = "source-000001"
    archive_type = CodexResponseArchive
    auxiliary_ledgers = ("chat",)
    supports_text_retry = False
    after_output_limit = None
    initial_output_cap = 8192

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        old = _read(manifest)
        state = _read(self.source / "status.json")
        budget = old["budget"]
        self.text_only = binding.get("after_undeclared_apply_patch") is True
        if self.text_only and not self.supports_text_retry:
            raise ValueError("Text-only retry is unavailable for this native profile")
        allowed = {"directory", "manifest_sha256", self.binding_name}
        if self.text_only:
            allowed.add("after_undeclared_apply_patch")
        previous_binding = old.get("first_source_call")
        if (
            set(binding) != allowed
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != (self.benchmark, self.algorithm, "codex")
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["image"] != image or old["upstream_commit"] != upstream
            or bool(previous_binding) != self.text_only or old.get("invocation_prefix")
            or (self.source / "trust/selection.json").exists()
            or state["status"] != "failed" or "TransportError" not in state["error"]
            or [p.name for p in (self.source / "invocations").iterdir()] != [self.invocation]
            or [e["name"] for e in old["environments"]] != [self.environment]
            or any(old.get(key) != value for key, value in recipe.items() if key not in ("budget", "first_source_call"))
            or budget["per_call_output"] != (32768 if self.text_only else self.initial_output_cap)
            or recipe["budget"] != {**budget, "per_call_output": 32768}
        ):
            raise ValueError("Expected a first Codex rollout stopped at its archived output cap")
        folder = self.source / "invocations" / self.invocation
        self.inputs, process, result = (_read(folder / file) for file in ("input.json", "process.json", "result.json"))
        count = process["inference_calls"]
        if (
            signature(self.inputs) != result["input_sha256"] or process["returncode"]
            or count != (8 if self.text_only else self.truncated_call)
            or result["document"]["status"] != "error"
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": count}]
            or any(ledger_status(self.source / f"provider-{role}")["calls"] for role in self.auxiliary_ledgers)
        ):
            raise ValueError("Original Codex output limit is not the terminal target interruption")
        self.verify_original_input(old)
        self.rejected = f"{self.invocation}-{count:04d}"
        previous = None
        if self.text_only:
            previous = type(self)(
                previous_binding, {**recipe, "first_source_call": previous_binding}, image, upstream,
            )
            for index, (_, _, checksum) in enumerate(previous.archive.entries, 1):
                witness = _read(folder / f"{self.invocation}-{index:04d}-archived.json")
                if (
                    witness["source"] != str(previous.source) or witness["sequence"] != index
                    or witness["stored_request_sha256"] != checksum
                    or witness["reused_model_reply"] != (index < len(previous.archive.entries))
                    or witness["expected_normalized_sha256"] != witness["observed_normalized_sha256"]
                ):
                    raise ValueError("Codex intermediate replay changed its archived prefix")
        self.archive = self.archive_type(self.source, self.invocation, budget["per_call_output"],
                                            rejected_call=self.rejected,
                                            rejection="undeclared_apply_patch" if self.text_only else "max_output_tokens",
                                            previous=previous.archive if previous else None)
        ledger = ledger_status(self.source / "provider-responses")
        self.request_count = len(ledger["calls"])
        carried = len(previous.archive.entries) - 1 if previous else 0
        if self.request_count + carried != count or len(self.archive.entries) != count:
            raise ValueError("Codex original requests do not match the recorded Codex process")
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.spent = settled_spend(self.source, self.request_count)
        if previous:
            self.request_count += previous.request_count
            self.input_tokens += previous.input_tokens
            self.output_tokens += previous.output_tokens
            self.spent += previous.spent

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def verify_original_input(self, manifest):
        if self.inputs.get("environment") is not None:
            raise ValueError("An unexpected stateful environment was present in the original source")

    def bind(self, output, payload, invoke):
        actual = payload["config"]
        original = self.inputs["config"]
        if (
            output.name != self.invocation
            or Path(actual["source_dir"]).resolve() != (output.parents[1] / "seed").resolve()
            or {**payload, "config": {**actual, "source_dir": original["source_dir"]}} != self.inputs
        ):
            raise ValueError("Codex resumed native source task or configuration changed")

        return self.archive.bind_transport(
            output, invoke, source=self.source,
            resume_request=self._final_text if self.text_only else self.after_output_limit,
        )
