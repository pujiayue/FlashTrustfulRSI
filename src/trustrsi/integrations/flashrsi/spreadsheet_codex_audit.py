"""Continue an interrupted Codex workbook audit from verified tool replies."""

import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark

from .codex_source_recovery import CodexSourceOutputContinuation
from .runtime.codex_archive import CodexResponseArchive
from .runtime.responses import DeepSeekResponsesProvider, validate_response
from .spreadsheetbench2_receipts import (
    _FORMULA_ADDRESS, _matching_calls, _snapshot_invocation, spreadsheet_witnesses, verify_workbook_observations,
)


def _read(path):
    return json.loads(path.read_bytes())


def _audit_arm(name, role, repetition):
    suffix = "" if repetition == 1 else f"-rep{repetition}"
    return f"{name}-{role}{suffix}"


class _WorkbookResponseArchive(CodexResponseArchive):
    @staticmethod
    def _rebase_workdir(item, current, replacement):
        if current and replacement and item.get("type") == "function_call" and item["name"] == "exec_command":
            raw = item.get("arguments", "")
            args = json.loads(raw)
            listing = f"find {current} -maxdepth 2 -type f -printf '%p %s bytes\\n'"
            if args.get("cmd") == listing and args.get("workdir") == current and raw.count(current) == 2:
                return {**item, "arguments": raw.replace(current, replacement)}
        return CodexResponseArchive._rebase_workdir(item, current, replacement)

    @staticmethod
    def _normalize_command_output(call, output, root):
        output = CodexResponseArchive._normalize_command_output(call, output, root)
        if (call["name"] == "exec_command"
                and json.loads(call["arguments"])["cmd"].startswith("python /workspace/environment/tool.py workbook_read ")):
            output = _FORMULA_ADDRESS.sub(r"<\1 object>", output)
        return output


class SpreadsheetCodexAuditTail:
    """Replay exact earlier tool steps against a fresh copy of the same workbook."""

    def __init__(self, run, role, inputs, request, count, cap, *, output_truncated=False):
        self.role, self.inputs = role, inputs
        self.invocation = f"{role}-000001"
        self.first_missing = f"{self.invocation}-{count:04d}"
        self.output_truncated = output_truncated
        boundary = (
            {"rejected_call": self.first_missing, "rejection": "max_output_tokens"}
            if output_truncated else {"pending_native_request": request}
        )
        self.archive = _WorkbookResponseArchive(run, self.invocation, cap, **boundary)
        if len(self.archive.entries) != count:
            raise ValueError("Codex workbook ledger does not match the interrupted invocation")
        self.proof = {"first_missing_call": self.first_missing, "archived_model_replies": count - 1}
        if output_truncated:
            self.proof["truncated_payload_sha256"] = self.archive.entries[-1][2]
        else:
            self.proof["unbilled_payload_sha256"] = digest(request)

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def bind(self, output, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if output.name != self.invocation or {**payload, "config": config} != self.inputs:
            raise ValueError("The continued Codex workbook task or environment changed")

        return self.archive.bind_transport(
            output, invoke, resume_request=self._resume_tool_turn if self.output_truncated else None,
        )

    @staticmethod
    def _resume_tool_turn(body):
        return {**body, "input": [*body["input"], {
            "type": "message", "role": "user", "content": [{
                "type": "input_text",
                "text": "Continue from the observed workbook state. Keep reasoning brief. Make the next small "
                        "necessary edit or submit the completed workbook using the tools already offered.",
            }],
        }]}


def reconcile_spreadsheet_codex_audit(run):
    run = Path(run).resolve()
    trust = run / "trust"
    manifest, state = (_read(run / filename) for filename in ("manifest.json", "status.json"))
    (audit,) = manifest["audits"]
    (environment,) = manifest["environments"]
    name = audit["name"]
    method = manifest["algorithm"]["name"]
    profiles = {
        "gepa": (False, 17, ("initial", 1), ()),
        "evo_harness": (True, 15, ("initial", 1), ()),
        "arbor": (True, 10, ("initial", 2), (("initial", 1),)),
        "modular_rsi": (True, 15, ("frozen", 1), (
            ("initial", 1), ("initial", 2), ("selected", 1), ("selected", 2),
        )),
    }
    if method not in profiles:
        raise ValueError("Unsupported SpreadsheetBench2 Codex boundary")
    output_truncated, expected_count, pending, retained = profiles[method]
    failure_type = "TransportError" if output_truncated else "BudgetExceeded"
    completed = {_audit_arm(name, *arm) for arm in retained}
    if (
        (manifest["source"]["name"], manifest["harness"]) != ("spreadsheetbench2", "codex")
        or audit["benchmark"]["name"] != "spreadsheetbench2"
        or environment["name"] != "spreadsheetbench2-native-runtime"
        or manifest["model"] != "deepseek-flash" or manifest["scope"] != "development_only"
        or manifest["formal_data_used"] or manifest["runs_formal_eval"] or manifest.get("resume_from")
        or state["status"] != "failed" or failure_type not in state["error"]
        or {p.stem for p in trust.glob(f"{name}-*.json")} != completed
    ):
        raise ValueError("Expected SpreadsheetBench2 native selection before its first complete audit")
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    if manifest["input_membership"][name] != [task.task_id] or task.task_id in {
        task_id for rows in manifest["input_membership"]["source"].values() for task_id in rows
    }:
        raise ValueError("The SpreadsheetBench2 audit differs from the frozen developer split")
    role = _audit_arm(name, *pending)
    invocation = f"{role}-000001"
    directory = run / "invocations" / invocation
    files = tuple(directory / filename for filename in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, files)
    snapshots = _read(trust / "selection.json")["snapshots"]
    pending_snapshot = snapshots["initial" if pending[0] == "frozen" else pending[0]]["id"]
    (failed_file, failed), = (
        (path, episode) for path in (run / "environment-spreadsheetbench2").glob("*.json")
        if (episode := _read(path))["status"] == "failed" and episode["task_id"] == task.task_id
    )
    count = process["inference_calls"]
    if (
        inputs["snapshot_id"] != pending_snapshot or signature(inputs) != result["input_sha256"]
        or inputs["environment"]["task_id"] != task.task_id
        or inputs["environment"]["task_checksum"] != failed["task_checksum"]
        or failed["task_checksum"] != task.metadata["task_checksum"]
        or result["document"]["status"] != "error" or process["returncode"]
        or count != expected_count or process["wire_errors"] != [{"error_type": failure_type, "calls": count}]
        or failed["phase"] != "harness" or failed["submission"] is not None
    ):
        raise ValueError("The original Codex audit did not stop at the evidenced turn")
    verify_workbook_observations(Path(task.env) / "environment/input.xlsx", failed["tools"])
    request = None if output_truncated else run / "provider-responses" / f"{invocation}-{count:04d}-native.json"
    tail = SpreadsheetCodexAuditTail(
        run, role, inputs, request, count, manifest["budget"]["per_call_output"], output_truncated=output_truncated,
    )
    audits = {}
    original_calls = tuple(settled(run, "responses", DeepSeekResponsesProvider.endpoint,
                                  witnessed_rejection=tail.first_missing)) if retained else ()
    grade = spreadsheet_witnesses(run, benchmark, environment) if retained else None
    entries = []
    for saved_role, repetition in retained:
        snapshot = snapshots[saved_role]["id"]
        stage = _audit_arm(name, saved_role, repetition)
        archive = trust / f"{stage}.json"
        (row,) = _read(archive)
        original_files, _, original_process, original = _snapshot_invocation(run, stage, snapshot)
        added, suffix_length, _ = grade(row, snapshot)
        calls = _matching_calls(original_calls, original_files[0].parent.name, original_process["inference_calls"])
        for _, _, reply, *_ in calls:
            validate_response(reply)
        if (row["task"]["task_id"] != task.task_id or row["messages"][0]["snapshot_id"] != snapshot
                or original_process["wire_errors"] or original["status"] != "finished"
                or any(row[k] != original[k] for k in ("status", "output", "usage", "error_message"))
                or row["messages"][1:-suffix_length] != original["messages"]):
            raise ValueError("Saved Codex workbook audit differs from the actual execution")
        entries.append({"role": saved_role, "repetition": repetition, "snapshot_id": snapshot,
                        "evidence": archive.name, "sha256": digest(archive), "reused": False,
                        "witnesses": [{"file": str(f.relative_to(run)), "sha256": digest(f)}
                                      for f in (*original_files, *added)]})
    if entries:
        audits[name] = {"task_ids": [task.task_id], "executions": entries}
    witnesses = (*files, failed_file) if request is None else (*files, failed_file, request)
    discarded = {"discarded": {"provider": "provider-responses", "call_id": tail.first_missing,
                               "state": "invalid_response"}} if output_truncated else {}
    return {
        "schema": "trustrsi.reconciled-executions.v1",
        "reconciler": "spreadsheet-codex-output" if output_truncated else "spreadsheet-codex-budget",
        "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0, "audits": audits,
        "pending_witnesses": [{"file": str(path.relative_to(run)), "sha256": digest(path)}
                               for path in witnesses],
        **discarded,
    }, tail


class SpreadsheetCodexSourceContinuation(CodexSourceOutputContinuation):
    """Rebuild the original read-only tool history of the first source workbook."""

    benchmark = "spreadsheetbench2"
    algorithm = "adas"
    environment = "spreadsheetbench2-native-runtime"
    binding_name = "spreadsheet_codex_output_limit"
    archive_type = _WorkbookResponseArchive
    truncated_call = 12
    after_output_limit = staticmethod(SpreadsheetCodexAuditTail._resume_tool_turn)

    def verify_original_input(self, manifest):
        identity = self.inputs["environment"]
        membership = create_benchmark(manifest["source"]).load()
        task, = (row for split in ("train", "dev") for row in membership[split]
                 if row.task_id == identity["task_id"])
        declared = manifest["input_membership"]["source"]
        (record,) = (self.source / "environment-spreadsheetbench2").glob("*.json")
        previous = _read(record)
        if (
            self.inputs.get("editing") or task.task_id not in {*declared["train"], *declared["dev"]}
            or identity["task_checksum"] != task.metadata["task_checksum"]
            or previous["task_id"] != task.task_id or previous["task_checksum"] != identity["task_checksum"]
            or previous["status"] != "failed" or previous["phase"] != "harness" or previous["submission"] is not None
            or not previous["tools"]
            or any(row["name"] not in {"workbook_read", "workbook_sheets", "workbook_scan_errors"}
                   for row in previous["tools"])
        ):
            raise ValueError("Expected the sealed, read-only source workbook interruption")
        verify_workbook_observations(Path(task.env) / "environment/input.xlsx", previous["tools"])
