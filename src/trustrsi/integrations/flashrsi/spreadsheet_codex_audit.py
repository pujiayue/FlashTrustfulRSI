"""Continue the original Codex workbook audit at an unbilled request boundary."""

import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi import create_benchmark

from .runtime.codex_archive import CodexResponseArchive
from .spreadsheetbench2_receipts import _FORMULA_ADDRESS, verify_workbook_observations


def _read(path):
    return json.loads(path.read_bytes())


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

    def __init__(self, run, role, inputs, request, count, cap):
        self.role, self.inputs = role, inputs
        self.invocation = f"{role}-000001"
        self.archive = _WorkbookResponseArchive(run, self.invocation, cap, pending_native_request=request)
        if len(self.archive.entries) != count:
            raise ValueError("Codex workbook ledger does not match the exhausted invocation")
        self.first_missing = f"{self.invocation}-{count:04d}"
        self.proof = {"first_missing_call": self.first_missing, "unbilled_payload_sha256": digest(request),
                      "archived_model_replies": count - 1}

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def bind(self, output, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if output.name != self.invocation or {**payload, "config": config} != self.inputs:
            raise ValueError("The continued Codex workbook task or environment changed")

        return self.archive.bind_transport(output, invoke)


def reconcile_spreadsheet_codex_audit(run):
    run = Path(run).resolve()
    trust = run / "trust"
    manifest, state = (_read(run / filename) for filename in ("manifest.json", "status.json"))
    (audit,) = manifest["audits"]
    (environment,) = manifest["environments"]
    name = audit["name"]
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        != ("spreadsheetbench2", "gepa", "codex")
        or audit["benchmark"]["name"] != "spreadsheetbench2"
        or environment["name"] != "spreadsheetbench2-native-runtime"
        or manifest["model"] != "deepseek-flash" or manifest["scope"] != "development_only"
        or manifest["formal_data_used"] or manifest["runs_formal_eval"] or manifest.get("resume_from")
        or state["status"] != "failed" or "BudgetExceeded" not in state["error"]
        or any(trust.glob(f"{name}-*.json"))
    ):
        raise ValueError("Expected SpreadsheetBench2 native selection before its first complete audit")
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    if manifest["input_membership"][name] != [task.task_id] or task.task_id in {
        task_id for rows in manifest["input_membership"]["source"].values() for task_id in rows
    }:
        raise ValueError("The SpreadsheetBench2 audit differs from the frozen developer split")
    role = f"{name}-initial"
    invocation = f"{role}-000001"
    directory = run / "invocations" / invocation
    files = tuple(directory / filename for filename in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, files)
    initial = _read(trust / "selection.json")["snapshots"]["initial"]["id"]
    (failed_file, failed), = (
        (path, episode) for path in (run / "environment-spreadsheetbench2").glob("*.json")
        if (episode := _read(path))["status"] == "failed" and episode["task_id"] == task.task_id
    )
    count = process["inference_calls"]
    if (
        inputs["snapshot_id"] != initial or signature(inputs) != result["input_sha256"]
        or inputs["environment"]["task_id"] != task.task_id
        or inputs["environment"]["task_checksum"] != failed["task_checksum"]
        or failed["task_checksum"] != task.metadata["task_checksum"]
        or result["document"]["status"] != "error" or process["returncode"]
        or count != 17 or process["wire_errors"] != [{"error_type": "BudgetExceeded", "calls": count}]
        or failed["phase"] != "harness" or failed["submission"] is not None
    ):
        raise ValueError("The original Codex audit did not stop at the evidenced unbilled turn")
    verify_workbook_observations(Path(task.env) / "environment/input.xlsx", failed["tools"])
    request = run / "provider-responses" / f"{invocation}-{count:04d}-native.json"
    tail = SpreadsheetCodexAuditTail(run, role, inputs, request, count, manifest["budget"]["per_call_output"])
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "spreadsheet-codex-budget", "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0, "audits": {},
        "pending_witnesses": [{"file": str(path.relative_to(run)), "sha256": digest(path)}
                               for path in (*files, failed_file, request)],
    }, tail
