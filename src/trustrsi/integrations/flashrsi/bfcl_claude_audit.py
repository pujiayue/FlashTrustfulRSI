"""Resume a bounded BFCL holdout without repeating source evolution or settled turns."""

import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from trustrsi.deepseek_anthropic import MESSAGES_URL, native_inference_payload, validate_message
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.claude_source import _ReplayClaudeSource
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json


def _read(path):
    return json.loads(path.read_bytes())


class BFCLClaudeBudgetTail(_ReplayClaudeSource):
    """Continue the original conversation before its first native simulator verdict."""

    def __init__(self, run, manifest):
        (audit,) = manifest["audits"]
        self.role = f"{audit['name']}-initial"
        self.invocation = f"{self.role}-000001"
        (task,) = audit["benchmark"]["_prepared_splits"]["test"]
        folder = run / "invocations" / self.invocation
        inputs, process, result = (_read(folder / file) for file in ("input.json", "process.json", "result.json"))
        count = process["inference_calls"]
        boundary_path = run / "provider-messages" / f"{self.invocation}-native-{count:04d}.json"
        boundary = _read(boundary_path)
        ledger = ledger_status(boundary_path.parent)
        environment = max((run / "environment-bfcl").glob("*.json"))
        failure = _read(environment)
        initial = _read(run / "trust/selection.json")["snapshots"]["initial"]["id"]
        budget = manifest["budget"]
        if (
            audit["benchmark"]["name"] != "bfcl" or any((run / "trust").glob(f"{audit['name']}-*.json"))
            or process["returncode"] != 0 or count != 3 or result["document"]["status"] != "error"
            or inputs["editing"] or inputs["snapshot_id"] != initial or signature(inputs) != result["input_sha256"]
            or failure["status"] != "failed" or failure["task_id"] != task
            or failure["tools"] or failure["handoffs"] or failure["native"]
            or boundary["error_type"] != "BudgetExceeded"
            or boundary["error"] != "Insufficient remaining budget for this request reservation"
            or len(ledger["calls"]) != budget["requests"]
        ):
            raise ValueError("Expected the first ungraded BFCL holdout at its local Messages request ceiling")
        rows = [row for row in settled(run, "messages", MESSAGES_URL) if row[0].startswith(self.invocation + "-")]
        if [row[0] for row in rows] != [f"{self.invocation}-{index:04d}" for index in range(1, count)]:
            raise ValueError("BFCL holdout has missing or unsettled Messages turns")
        for _, _, reply, *_ in rows:
            validate_message(reply)
        self.expected = [(call, self.canonical(body), reply, checksum) for call, body, reply, _, _, checksum in rows]
        request, _ = native_inference_payload(boundary["body"], budget["per_call_output"])
        self.boundary = self.canonical(request)
        self.inputs = inputs
        self.tails = {self.invocation: self}
        self.restored, self.resumed, self.ready = [], False, Event()
        files = [folder / file for file in ("input.json", "process.json", "result.json")]
        self.receipt = {"original": str(run), "unbilled_call": f"{self.invocation}-{count:04d}",
                        "witnesses": {str(p.relative_to(run)): digest(p) for p in (*files, environment, boundary_path)}}

    def take(self, output, payload):
        config = payload["config"]
        if (self.resumed or output.name != self.invocation
                or Path(config["source_dir"]).resolve() != (output.parents[1] / "seed").resolve()
                or {**payload, "config": {**config, "source_dir": self.inputs["config"]["source_dir"]}} != self.inputs):
            raise ValueError("The resumed BFCL holdout differs from the sealed task or snapshot")

    def transport(self, provider, output):
        def resume(protocol, body, request_id=None):
            if not self.resumed and self.canonical(body) != self.boundary:
                raise ValueError("The first unbilled BFCL tool exchange changed during replay")
            return provider.invoke(protocol, body, request_id=request_id)

        return super().transport(SimpleNamespace(budget=provider.budget, db=provider.db, invoke=resume), output)

    def verify(self, destination):
        if not self.resumed or len(self.restored) != len(self.expected):
            raise ValueError("The BFCL audit did not finish its settled tool prefix")
        write_json(destination / "continued-bfcl-claude-audit.json", {**self.receipt, "reused": self.restored})


def reconcile_bfcl_claude_budget(run):
    run = Path(run).resolve()
    file = run / "manifest.json"
    manifest = _read(file)
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"]) != ("bfcl", "modular_rsi", "claude_code")
        or manifest["scope"] != "development_only" or manifest["formal_data_used"] or manifest["runs_formal_eval"]
        or manifest["model"] != "deepseek-flash" or manifest.get("resume_from")
        or _read(run / "status.json")["status"] != "failed"
    ):
        raise ValueError("Expected the sealed ModularRSI Claude Code BFCL development holdout")
    tail = BFCLClaudeBudgetTail(run, manifest)
    return {"schema": "trustrsi.reconciled-executions.v1", "reconciler": "bfcl-claude-budget",
            "source": str(run), "manifest_sha256": digest(file), "audits": {}, "model_calls": 0,
            **tail.receipt}, tail
