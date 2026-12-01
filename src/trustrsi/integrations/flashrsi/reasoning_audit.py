"""Verify original independent MiniAgent audits before reusing matching versions."""

from collections import defaultdict
from pathlib import Path

from trustrsi.evidence.audit import verified_executions
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled

from .balance_source import _ENDPOINT, _read


class ReasoningAuditArchive:
    """Expose only the matching roles of an independently graded audit."""

    def __init__(self, source, manifest_sha256, audit, benchmark):
        source = Path(source).resolve()
        manifest = _read(source / "manifest.json")
        trust = source / "trust"
        archive = trust / f"{audit}-executions.json"
        spec, = manifest["audits"]
        if (
            digest(source / "manifest.json") != manifest_sha256
            or manifest["scope"] != "development_only" or manifest["formal_data_used"]
            or manifest["runs_formal_eval"] or manifest["model"] != "deepseek-flash"
            or (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
            != ("evoagentbench-reasoning-subset", "gepa", "miniagent")
            or spec["name"] != audit or spec["benchmark"]["name"] != "evoagentbench-reasoning-subset"
            or benchmark.name != "math"
            or _read(source / "status.json").get("error") != "Incomplete official inference receipts"
        ):
            raise ValueError("Expected the original independent GEPA MiniAgent audit")
        evidence, _, executions, unfinished = verified_executions(trust, audit, benchmark)
        source_ids = {task for group in manifest["input_membership"]["source"].values() for task in group}
        if (
            unfinished or not evidence["source_split_checked"] or any(row.reused for row in executions)
            or evidence["task_ids"] != manifest["input_membership"][audit]
            or source_ids.intersection(evidence["task_ids"])
            or {(e.role, e.repetition) for e in executions}
            != {("initial", 1), ("initial", 2), ("selected", 1), ("selected", 2), ("frozen", 1)}
        ):
            raise ValueError("Archived reasoning score lacks independent role evidence")
        ledger = defaultdict(list)
        for ident, _, reply, *_ in settled(
            source, "chat", _ENDPOINT,
            witnessed_rejection=("source-000007-0001", "source-000010-0002"),
        ):
            if ident.startswith(audit + "-"):
                ledger[ident.rsplit("-", 1)[0]].append((ident, reply))
        self.executions = {}
        for execution in executions:
            row, = execution.rows
            ident = Path(execution.evidence).stem + "-000001"
            folder = source / "invocations" / ident
            inputs, process, result = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
            native = result["document"]["native_result"]
            calls = ledger.pop(ident)
            final, = calls[-1][1]["choices"]
            if (
                process["returncode"] or process["inference_calls"] != len(calls)
                or [call for call, _ in calls] != [f"{ident}-{i:04d}" for i in range(1, len(calls) + 1)]
                or signature(inputs) != result["input_sha256"] or inputs["editing"] or inputs.get("environment")
                or inputs["snapshot_id"] != execution.snapshot_id
                or row.messages[0]["snapshot_id"] != execution.snapshot_id
                or inputs["prompt"] != row.task.question or tuple(row.messages[1:]) != tuple(native["messages"])
                or native["stop_reason"] != "completed" or final["finish_reason"] != "stop"
                or final["message"]["content"] != native["answer"] or native["answer"] != row.output
            ):
                raise ValueError("Archived holdout differs from its original native MiniAgent execution")
            self.executions[execution.role, execution.repetition] = execution
        if ledger:
            raise ValueError("Unexpected later model calls in the archived holdout")
        self.binding = {
            "source": str(source), "manifest_sha256": manifest_sha256, "audit": audit,
            "selection_sha256": digest(trust / "selection.json"), "executions_sha256": digest(archive),
            "type": "reasoning-gepa-miniagent",
        }

    def match(self, role, repetition, snapshot_id, tasks):
        execution = self.executions.get((role, repetition))
        if execution is not None and execution.snapshot_id == snapshot_id:
            if tuple(row.task for row in execution.rows) != tasks:
                raise ValueError("Archived audit role differs from its frozen task definitions")
            return execution.rows
        return None

    @classmethod
    def verify_saved(cls, directory, audit, benchmark, binding, executions):
        directory = Path(directory)
        current = _read(directory.parent / "manifest.json")
        source = Path(binding["source"]).resolve()
        original = _read(source / "manifest.json")
        prefix = current.get("invocation_prefix") or {}
        if (
            not prefix.get("reasoning_gepa_miniagent_prefix")
            or Path(prefix["directory"]).resolve() != source
            or prefix["manifest_sha256"] != binding["manifest_sha256"]
            or current["scope"] != "development_only" or current["formal_data_used"] or current["runs_formal_eval"]
            or any(current.get(key) != original.get(key) for key in (
                "source", "audits", "algorithm", "model", "harness", "target", "audit_schedule",
                "image", "upstream_commit", "input_membership",
            ))
        ):
            raise ValueError("Saved archived holdout differs from the verified GEPA recipe")
        archive = cls(source, binding["manifest_sha256"], audit, benchmark)
        if archive.binding != binding:
            raise ValueError("Original independent audit seal changed")
        witnessed = []
        for execution in executions:
            if not execution.reused:
                continue
            old = archive.executions.get((execution.role, execution.repetition))
            if (
                old is None or old.snapshot_id != execution.snapshot_id
                or digest(directory / execution.evidence) != digest(source / "trust" / old.evidence)
            ):
                raise ValueError("Reused execution differs from its role's original independent grade")
            witnessed.append(execution.evidence)
        return tuple(witnessed)
