"""Recover an AppWorld source batch with its original native Responses transcript."""

from dataclasses import replace
import json
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json

from .runtime.codex_archive import CodexResponseArchive


def _read(path):
    return json.loads(path.read_bytes())


class _SourceInvocation:
    def __init__(self, run, number, length, cap):
        self.run = run
        self.name = f"source-{number:06d}"
        self.rejected = f"{self.name}-{length:04d}" if number == 2 else None
        directory = run / "invocations" / self.name
        self.inputs = _read(directory / "input.json")
        process, result = (_read(directory / name) for name in ("process.json", "result.json"))
        if (
            signature(self.inputs) != result["input_sha256"] or process["returncode"] != 0
            or process["inference_calls"] != length
            or result["document"]["status"] != ("error" if self.rejected else "finished")
            or any(item["error_type"] == "TransportError" for item in process["wire_errors"][:-1])
            or (self.rejected and process["wire_errors"][-1:] != [{"error_type": "TransportError", "calls": length}])
            or (not self.rejected and process["wire_errors"])
        ):
            raise ValueError("Unexpected AppWorld source process receipt")
        self.archive = CodexResponseArchive(run, self.name, cap, rejected_call=self.rejected)
        if len(self.archive.entries) != length:
            raise ValueError("AppWorld source requests do not match the recorded process")

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    def prepare_bundle(self, bundle):
        """Pin the archived clock only in this disposable Codex adapter copy."""
        adapter = bundle / "flashrsi/agents/codex/_python.py"
        code = adapter.read_text()
        model = '            settings["model"] = config["llm"]["model_name"]'
        if code.count(model) != 1:
            raise ValueError("Codex temporary runtime date binding changed")
        date = self.archive.original_date
        adapter.write_text(code.replace(model, model + f'\n            settings["_current_date"] = {date!r}', 1))

    def bind(self, output, payload, invoke):
        config = dict(payload["config"])
        if Path(config["source_dir"]).resolve() != (output.parents[1] / "seed").resolve():
            raise ValueError("AppWorld continuation must have an isolated seed")
        config["source_dir"] = self.inputs["config"]["source_dir"]
        if {**payload, "config": config} != self.inputs:
            raise ValueError("AppWorld source inputs changed")

        def replay(protocol, body, request_id=None):
            if self.used:
                if not self.rejected or protocol != "responses" or not request_id or not request_id.startswith(self.name + "-"):
                    raise ValueError("Unexpected call after the sealed AppWorld source episode")
                sequence = request_id.rsplit("-", 1)[-1]
                if not sequence.isdigit() or int(sequence) <= len(self.archive.entries):
                    raise ValueError("Repeated archived AppWorld request")
            else:
                answer = self.archive.invoke(protocol, body, request_id)
                witness = self.archive.witnesses[-1]
                write_json(output / f"{request_id}-archived.json", {
                    "source": str(self.run), "reused_model_reply": answer is not None, **witness,
                })
                if answer is not None:
                    return answer
            return invoke(protocol, body, request_id=request_id)

        return replay


class AppWorldCodexBalanceFirstCall:
    """Keep the first training task and resume the second at its billing rejection."""

    prior = None

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        original = _read(manifest)
        if (
            digest(manifest) != binding["manifest_sha256"]
            or original["image"] != image or original["upstream_commit"] != upstream
            or original["source"]["name"] != "appworld" or original["algorithm"]["name"] != "opro"
            or original["harness"] != "codex" or original["model"] != "deepseek-flash"
            or original["runs_formal_eval"] is not False or original.get("first_source_call")
            or (self.source / "trust/selection.json").exists()
            or _read(self.source / "status.json")["status"] != "failed"
        ):
            raise ValueError("Expected a sealed AppWorld OPRO × Codex developer balance failure")
        for key, value in recipe.items():
            if key != "first_source_call" and original.get(key) != value:
                raise ValueError(f"AppWorld continuation changed {key}")
        budget = original["budget"]["per_call_output"]
        first = _SourceInvocation(self.source, 1, 37, budget)
        second = _SourceInvocation(self.source, 2, 39, budget)
        self.invocations = {entry.name: entry for entry in (first, second)}
        if (
            list(original["input_membership"]["source"]["train"])
            != [entry.inputs["environment"]["task_id"] for entry in (first, second)]
            or first.inputs["snapshot_id"] != second.inputs["snapshot_id"]
            or ledger_status(self.source / "provider-chat")["calls"]
        ):
            raise ValueError("The archived AppWorld batch includes unexpected tasks or worker replies")
        ledger = ledger_status(self.source / "provider-responses")
        self.request_count = len(ledger["calls"])
        if self.request_count != sum(len(entry.archive.entries) for entry in self.invocations.values()):
            raise ValueError("AppWorld ledger contains additional requests")
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.spent = settled_spend(self.source, self.request_count)

    def for_invocation(self, name):
        return self.invocations.get(name)

    @property
    def used(self):
        return all(entry.used for entry in self.invocations.values())

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)
