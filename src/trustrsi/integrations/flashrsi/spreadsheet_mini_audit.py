"""Continue a frozen MiniAgent workbook audit after a local input budget stop."""

import json
from pathlib import Path

from trustrsi.core.types import AuditSchedule
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.final_answer import SourceBudgetTail
from trustrsi.evidence.invocation_prefix import settled_spend
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .spreadsheet_source_budget import _require
from .spreadsheetbench2_receipts import (
    _CHAT, _matching_calls, _read, _snapshot_invocation, _source_final_text, _workbook_request_values,
    spreadsheet_witnesses, verify_workbook_observations,
)


class _MiniWorkbookBudgetTail(SourceBudgetTail):
    @staticmethod
    def matches_request(current, archived):
        return _workbook_request_values(current, "miniagent") == _workbook_request_values(archived, "miniagent")


class SpreadsheetMiniAuditTail:
    def __init__(self, run, role, files, count):
        self.role = role
        self.invocation = files[0].parent.name
        self.original = _read(files[0])
        self.tail = _MiniWorkbookBudgetTail(run, files[0].parent, count, environment=self.original["environment"])
        self.tails = {self.invocation: self.tail}
        self.proof = self.tail.witness(f"{self.invocation}-{count + 1:04d}")

    @property
    def used(self):
        return self.tail.resumed

    def take(self, directory, payload):
        config = {**payload["config"], "source_dir": self.original["config"]["source_dir"]}
        _require(directory.name == self.invocation and {**payload, "config": config} == self.original,
                 "Frozen MiniAgent workbook continuation changed the task or selected snapshot")


def reconcile_spreadsheet_mini_audit(run):
    """Verify earlier arms and authenticate the selected version's next unissued call."""
    run = Path(run).resolve()
    manifest = _read(run / "manifest.json")
    state = _read(run / "status.json")
    audit, = manifest["audits"]
    config, = manifest["environments"]
    parent = manifest["invocation_prefix"]
    trust = run / "trust"
    name = audit["name"]
    roles = (f"{name}-initial", f"{name}-initial-rep2")
    _require((manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
             == ("spreadsheetbench2", "gepa", "miniagent") and audit["benchmark"]["name"] == "spreadsheetbench2"
             and manifest["scope"] == "development_only" and not manifest["formal_data_used"]
             and not manifest["runs_formal_eval"] and manifest["model"] == "deepseek-flash"
             and state == {"status": "failed", "error_type": "RuntimeError",
                           "error": "Native harness did not finish the workbook episode (BudgetExceeded)"}
             and parent.get("spreadsheet_gepa_budget_prefix") is True and not manifest.get("resume_from")
             and config["name"] == "spreadsheetbench2-native-runtime"
             and AuditSchedule(**manifest["audit_schedule"])
             == AuditSchedule(repeats=2, frozen_repeats=1, checkpoint_indices=(1,))
             and {p.stem for p in trust.glob(f"{name}-*.json")} == set(roles),
             "Expected the developer workbook audit interrupted after two initial-version scores")
    root = Path(parent["directory"]).resolve()
    _require(digest(root / "manifest.json") == parent["manifest_sha256"], "The workbook source binding changed")
    inherited = tuple(settled(root, "chat", _CHAT))
    usage = manifest["replayed_usage"]
    _require(usage == dict(requests=len(inherited), input_tokens=sum(r[3] for r in inherited),
                           output_tokens=sum(r[4] for r in inherited), accounted_units=settled_spend(root, len(inherited))),
             "The inherited original workbook charges changed")
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    _require(manifest["input_membership"][name] == [task.task_id] and task.task_id not in {
        ident for split in manifest["input_membership"]["source"].values() for ident in split
    }, "The workbook holdout does not match the sealed split")
    verify = spreadsheet_witnesses(run, benchmark, config)
    snapshots = _read(trust / "selection.json")["snapshots"]
    calls = tuple(settled(run, "chat", _CHAT))
    entries = []
    for i, stem in enumerate(roles, 1):
        archive = trust / f"{stem}.json"
        row, = _read(archive)
        snapshot = snapshots["initial"]["id"]
        files, inputs, process, document = _snapshot_invocation(run, stem, snapshot)
        native = document["native_result"]
        attached, suffix, _ = verify(row, snapshot)
        observed = _matching_calls(calls, files[0].parent.name, process["inference_calls"])
        _require(row["task"] == native_adapter.records.task_record(task)
                 and row["messages"][0]["snapshot_id"] == inputs["snapshot_id"]
                 and row["messages"][1:-suffix] == native["messages"]
                 and row["output"] == native["answer"] == _source_final_text(observed[-1][2], "chat")
                 and row["status"] == "finished" and native["stop_reason"] == "completed",
                 "One of the previous MiniAgent workbook grades differs from its settled execution")
        entries.append({"role": "initial", "repetition": i, "snapshot_id": snapshot, "evidence": archive.name,
                        "sha256": digest(archive), "reused": False,
                        "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)}
                                      for p in (*files, *attached)]})
    stem = f"{name}-selected"
    files, inputs, process, document = _snapshot_invocation(run, stem, snapshots["selected"]["id"])
    pending = process["inference_calls"] - 1
    _matching_calls(calls, files[0].parent.name, pending)
    failure, = [p for p in (run / "environment-spreadsheetbench2").glob("*.json")
                if _read(p)["status"] == "failed"]
    failed = _read(failure)
    _require(failed["task_id"] == task.task_id and failed["task_checksum"] == task.metadata["task_checksum"]
             and failed["phase"] == "harness" and failed["submission"] is None
             and "'message': 'BudgetExceeded'" in document["native_result"]["stop_reason"],
             "The selected MiniAgent workbook did not stop at an unissued request")
    verify_workbook_observations(Path(task.env) / "environment/input.xlsx", failed["tools"], legacy_operation_hint=True)
    tail = SpreadsheetMiniAuditTail(run, stem, files, pending)
    body = json.dumps(tail.tail.request, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    inputs_reserved = len(body.encode()) + 4096
    budget = manifest["budget"]
    ledger = ledger_status(run / "provider-chat")
    remaining = budget["input_tokens"] - usage["input_tokens"] - ledger["accounted_input"]
    _require(inputs_reserved > remaining >= 0 and len(calls) + usage["requests"] < budget["requests"]
             and ledger["accounted_output"] + usage["output_tokens"] + tail.tail.request["max_tokens"] <= budget["output_tokens"],
             "The pending MiniAgent workbook request was not stopped solely by input reservation")
    tail.proof.update({"input_reservation": inputs_reserved, "previous_input_remaining": remaining})
    tail.inherited_ledger = ledger_status(root / "provider-chat")
    return {"schema": "trustrsi.reconciled-executions.v1", "reconciler": "spreadsheet-mini-audit-budget",
            "source": str(run), "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
            "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
            "spreadsheet_audit_tail": tail.proof,
            "pending_witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)}
                                  for p in (*files, failure)]}, tail
