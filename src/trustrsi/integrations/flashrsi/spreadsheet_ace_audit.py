"""Reconcile the sealed six-role SpreadsheetBench2 ACE audit before its last role."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled

from . import create_benchmark, native_adapter
from .spreadsheetbench2 import SpreadsheetBench2Environment
from .spreadsheetbench2_receipts import (
    _CHAT, _matching_calls, _read, _snapshot_invocation, spreadsheet_witnesses,
    verify_workbook_observations,
)


def _episode(run, stem, task, snapshot, calls):
    files, inputs, process, payload = _snapshot_invocation(run, stem, snapshot)
    paid = _matching_calls(calls, files[0].parent.name, process["inference_calls"])
    native = payload["native_result"]
    environment = inputs["environment"]
    if (
        process.get("wire_errors") or native["stop_reason"] != "completed"
        or environment["task_id"] != task.task_id
        or environment["task_checksum"] != task.metadata["task_checksum"]
        or [turn["call_id"] for turn in native["usage"]] != [receipt[2]["id"] for receipt in paid]
    ):
        raise ValueError("Archived workbook episode differs from its paid native execution")
    return inputs, native, files


def recover_spreadsheet_ace_audit(source, manifest, reference):
    """Use five independent native workbook grades and leave the checkpoint for runtime."""
    alternate = Path(reference["directory"]).resolve()
    manifest_path = alternate / "manifest.json"
    if set(reference) != {"directory", "manifest_sha256"} or digest(manifest_path) != reference["manifest_sha256"]:
        raise ValueError("Additional SpreadsheetBench2 manifest changed")
    older = _read(manifest_path)
    same_keys = (
        "scope", "formal_data_used", "runs_formal_eval", "model", "harness", "image", "upstream_commit",
        "source", "audits", "algorithm", "environments", "data_sha256", "input_membership", "target",
    )
    (audit,), (config,) = manifest["audits"], manifest["environments"]
    name = audit["name"]
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        != ("spreadsheetbench2", "ace", "miniagent")
        or audit["benchmark"]["name"] != "spreadsheetbench2" or name != "heldout"
        or manifest["scope"] != "development_only" or manifest["formal_data_used"] or manifest["runs_formal_eval"]
        or manifest["model"] != "deepseek-flash" or not manifest.get("resume_from")
        or any(manifest[key] != older[key] for key in same_keys)
        or manifest["budget"]["per_call_output"] != older["budget"]["per_call_output"]
        or manifest["audit_schedule"] != {"repeats": 2, "frozen_repeats": 1, "checkpoint_indices": [1]}
        or older["audit_schedule"] != {"repeats": 1, "frozen_repeats": 1}
        or _read(source / "status.json") != {
            "status": "failed", "error_type": "SandboxUnavailable", "error": "Container runtime deadline exceeded",
        }
        or _read(alternate / "status.json")["status"] != "completed"
    ):
        raise ValueError("Expected the original SpreadsheetBench2 ACE verifier interruption and its matching controls")

    selection = _read(source / "trust/selection.json")["snapshots"]
    other_selection = _read(alternate / "trust/selection.json")["snapshots"]
    if set(selection) != {"initial", "selected", "checkpoint-1"} or other_selection != {
        role: selection[role] for role in ("initial", "selected")
    }:
        raise ValueError("The additional workbook controls do not bind the original snapshots")
    for run, roles in ((source, selection), (alternate, other_selection)):
        for role, item in roles.items():
            native_adapter.snapshots.load_verified(
                run / "trust" / f"{role}.json", checksum=item["sha256"], snapshot_id=item["id"],
            )
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    membership = manifest["input_membership"]
    if membership[name] != [task.task_id] or any(task.task_id in ids for ids in membership["source"].values()):
        raise ValueError("SpreadsheetBench2 audit membership is not independent")

    source_calls = tuple(settled(source, "chat", _CHAT))
    extra_calls = tuple(settled(alternate, "chat", _CHAT))
    cached, evidence = {}, []
    baseline = None
    for run, calls, roles in (
        (source, source_calls, (("initial", 1, "initial"), ("initial", 2, "initial-rep2"))),
        (alternate, extra_calls, (("selected", 2, "selected"), ("frozen", 1, "frozen"))),
    ):
        verify = spreadsheet_witnesses(run, benchmark, config)
        for role, repeat, original in roles:
            stem = f"{name}-{original}"
            snapshot = selection["initial" if role == "frozen" else role]["id"]
            inputs, native, files = _episode(run, stem, task, snapshot, calls)
            path = run / "trust" / f"{stem}.json"
            row, = _read(path)
            if (
                row["task"] != native_adapter.records.task_record(task) or row["status"] != "finished"
                or row["messages"][0]["snapshot_id"] != snapshot or row["output"] != native["answer"]
                or row["messages"][1:1 + len(native["messages"])] != native["messages"]
                or row["usage"] != {"model_calls": native["usage"], "turns": native["turns"]}
            ):
                raise ValueError("SpreadsheetBench2 saved score differs from the witnessed invocation")
            witnesses, _, _ = verify(row, snapshot)
            cached[name, role, repeat] = (native_adapter.records.decode(
                {key: value for key, value in row.items() if key != "task"}, task=task,
            ),)
            evidence.append((role, repeat, (path, *files, *witnesses)))
            if (role, repeat) == ("initial", 1):
                baseline = inputs["config"], row["messages"][0]

    expected = selection["selected"]["id"]
    inputs, native, files = _episode(source, f"{name}-selected", task, expected, source_calls)
    environment_root = source / "environment-spreadsheetbench2"
    failures = tuple(
        (path, value) for path in environment_root.glob("*.json") if (value := _read(path))["status"] == "failed"
    )
    (failure_path, failure), = failures
    if (
        failure["error_type"] != "SandboxUnavailable" or failure["phase"] != "verifier"
        or failure["task_id"] != task.task_id or failure["task_checksum"] != task.metadata["task_checksum"]
        or inputs["config"] != baseline[0] or failure["tools"][-1]["name"] != "workbook_submit"
        or not config["guard_delivery_checklist"]
    ):
        raise ValueError("Expected one explicit workbook submission followed by a verifier deadline")
    submission = failure["submission"]
    workbook = environment_root / "workbooks" / submission["sha256"]
    if (
        failure["tools"][-1]["result"] != {"submitted": True, "sha256": submission["sha256"]}
        or digest(workbook) != submission["sha256"] or workbook.stat().st_size != submission["size"]
    ):
        raise ValueError("The originally submitted workbook has changed")
    scorer = SpreadsheetBench2Environment(SimpleNamespace(
        directory=source, native_benchmarks=(benchmark,), config=config,
    ))
    task_directory = scorer._native_files(task)
    with TemporaryDirectory(prefix="trustrsi-sheet-ace-regrade-") as temporary:
        score = scorer._grade(task_directory, workbook, Path(temporary) / "verify")
    event = {
        "type": "HarborVerifier", "task_id": task.task_id, "task_checksum": task.metadata["task_checksum"],
        "snapshot_id": expected, "rewards": score, "submission": submission,
        "submission_handoff": "explicit_tool", "verifier_environment_mode": "separate",
    }
    tools = failure["tools"]
    review = {
        "type": "GuardChecklistReview", "task_id": task.task_id, "checklist_sha256": scorer.checklist_sha256,
        "blocking_error": False, "verdicts": {
            "has_workbook": True,
            "made_cell_edit": verify_workbook_observations(
                task_directory / "environment/input.xlsx", tools[:-1], legacy_operation_hint=True,
            ),
            "tools_without_errors": all("error" not in tool["result"] for tool in tools),
        },
    }
    cached[name, "selected", 1] = (native_adapter.records.decode({
        "status": "finished", "output": native["answer"],
        "messages": [{**baseline[1], "snapshot_id": expected}, *native["messages"], *tools, review, event],
        "metrics": score, "usage": {"model_calls": native["usage"], "turns": native["turns"]},
    }, task=task),)
    evidence.append(("selected", 1, (*files, failure_path, workbook)))
    ledger = ledger_status(alternate / "provider-chat")
    return cached, ledger, {
        "kind": "spreadsheet-ace-five-workbook-grades", "remaining_role": "checkpoint-1",
        "original_control_manifest": {"path": str(manifest_path), "sha256": digest(manifest_path)},
        "arms": [
            {"role": role, "repetition": repeat, "scores": cached[name, role, repeat][0].metrics,
             "witnesses": [{"path": str(path), "sha256": digest(path)} for path in paths]}
            for role, repeat, paths in evidence
        ],
    }
