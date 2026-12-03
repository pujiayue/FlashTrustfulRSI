"""Replay audited trajectories from a TrustSession with the original native grader."""

from hashlib import sha256
import json
from pathlib import Path
import re

from trustrsi.protocols.holdout import audit_tasks
from trustrsi.core.types import AuditContext, AuditExecution
from .provenance import digest
from trustrsi.integrations.flashrsi import native_adapter


def verified_executions(directory, audit, benchmark, *, manifest=None):
    """Verify every record's identity and independently regrade completed executions."""
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', audit):
        raise ValueError('Invalid audit name')
    directory = Path(directory)
    if manifest is None:
        manifest = json.loads((directory / f'{audit}-executions.json').read_text())
    snapshots = json.loads((directory / 'selection.json').read_text())['snapshots']
    tasks = audit_tasks(benchmark)
    if [task.task_id for task in tasks] != manifest['task_ids']:
        raise ValueError('Audit task IDs differ from saved membership')
    for role, record in snapshots.items():
        if not re.fullmatch(r'initial|selected|checkpoint-[1-9][0-9]*', role):
            raise ValueError('Invalid saved snapshot role')
        path = directory / f'{role}.json'
        native_adapter.snapshots.load_verified(
            path, checksum=record['sha256'], snapshot_id=record['id'],
            error_message='Saved snapshot checksum or identity mismatch',
        )
    executions, unfinished, seen = [], set(), set()
    for record in manifest['executions']:
        role, rep = record['role'], record['repetition']
        if role not in {*snapshots, 'frozen'} or type(rep) is not int or rep < 1 or (role, rep) in seen:
            raise ValueError('Invalid or duplicate saved execution')
        seen.add((role, rep))
        suffix = '' if rep == 1 else f'-rep{rep}'
        filename = f'{audit}-{role}{suffix}.json'
        if record['evidence'] != filename:
            raise ValueError('Unexpected execution evidence name')
        snapshot_id = snapshots['initial' if role == 'frozen' else role]['id']
        content = (directory / filename).read_bytes()
        if snapshot_id != record['snapshot_id'] or sha256(content).hexdigest() != record['sha256']:
            raise ValueError('Saved execution checksum or snapshot identity mismatch')
        rows = []
        for task, data in zip(tasks, json.loads(content), strict=True):
            if native_adapter.records.task_record(task) != data.pop('task'):
                raise ValueError('Saved prompts, labels or task metadata differ from the native benchmark')
            rows.append(native_adapter.records.decode(data, task=task))
        if any(row.status != 'finished' for row in rows):
            if any(row.status == 'finished' for row in rows):
                raise ValueError('Mixed task completion needs per-task reconciliation before retry')
            unfinished.add((role,rep))
            continue
        graded = tuple(benchmark.grade(tuple(rows)))
        if tuple(row.task for row in graded) != tasks or any(
                row.metrics != native.metrics for row, native in zip(rows, graded, strict=True)):
            raise ValueError('Saved audit is incomplete or native scores did not reproduce')
        executions.append(AuditExecution(role, rep, snapshot_id, graded, filename, record['reused']))
    return manifest, snapshots, executions, unfinished


def load_audit_context(directory, audit, benchmark, *, recovery_binding=None):
    """Return a scoring context only when every saved execution is complete."""
    manifest,snapshots,executions,unfinished=verified_executions(directory,audit,benchmark)
    if unfinished:
        raise ValueError('Saved audit is incomplete or native scores did not reproduce')
    manifest = {k: v for k, v in manifest.items() if k != "witnessed_recovered_executions"}
    if saved_archive := manifest.get("source_audit_archive"):
        from trustrsi.integrations.flashrsi.reasoning_audit import ReasoningAuditArchive

        witnessed = ReasoningAuditArchive.verify_saved(directory, audit, benchmark, saved_archive, executions)
        manifest = dict(manifest, witnessed_recovered_executions=witnessed)
    if recovery_binding and (
        recovery_binding.get("reconciled_index") or recovery_binding.get("extend_audit_repeats") is True
    ):
        source = Path(recovery_binding["directory"]).resolve()
        if digest(source / "manifest.json") != recovery_binding["manifest_sha256"]:
            raise ValueError("Recovery source manifest changed")
        source_plan = json.loads((source / "manifest.json").read_bytes())
        if recovery_binding.get("extend_audit_repeats") is True:
            previous = independent_first_round(source, source_plan, recovery_binding, audit, benchmark)
            original = {run['evidence']: {key: run[key] for key in ('role', 'repetition', 'snapshot_id', 'sha256')}
                        for run in previous.provenance['executions']}
        else:
            recovered = load_reconciled_manifests(recovery_binding, source, [a["name"] for a in source_plan["audits"]])
            original = {r["evidence"]: r for r in recovered.get(audit, {}).get("executions", ())}
        locations = {}
        extension = source_plan.get("resume_from") or {}
        if recovery_binding.get("reconciled_index") and extension.get("extend_audit_repeats") is True:
            # A repeat may stop before the already-paid frozen control is copied locally.
            parent = Path(extension["directory"]).resolve()
            prior = load_reconciled_manifests(extension, parent, [audit], ancestors=frozenset({source}))
            for record in prior[audit]["executions"]:
                name = record["evidence"]
                if record["role"] == "frozen" and name not in original and not (source / "trust" / name).exists():
                    original[name] = record
                    locations[name] = parent
        verified = []
        for run in executions:
            if not run.reused or run.evidence not in original:
                continue
            record = original[run.evidence]
            if (record.get("reused", False) or record["role"] != run.role or record["repetition"] != run.repetition
                    or record["snapshot_id"] != run.snapshot_id
                    or record["sha256"] != digest(Path(directory) / run.evidence)
                    or record["sha256"] != digest(locations.get(run.evidence, source) / "trust" / run.evidence)):
                raise ValueError("Recovered audit differs from the witnessed source execution")
            verified.append(run.evidence)
        manifest = dict(manifest, witnessed_recovered_executions=tuple(verified))
    if recovery_binding and (compiler := recovery_binding.get("swepro_compiler_regrade")):
        from trustrsi.integrations.flashrsi.swepro_compiler_audit import recover_swepro_compiler_audit

        source = Path(recovery_binding["directory"]).resolve()
        plan = source / "manifest.json"
        if digest(plan) != recovery_binding["manifest_sha256"]:
            raise ValueError("Recovered compiler audit source manifest changed")
        restored, receipt = recover_swepro_compiler_audit(source, json.loads(plan.read_bytes()), compiler)
        (initial,) = (run for run in executions if run.role == "initial" and run.repetition == 1)
        if (not initial.reused or initial.snapshot_id != receipt["snapshot_id"]
                or tuple(map(native_adapter.trajectory_record, initial.rows)) !=
                tuple(map(native_adapter.trajectory_record, restored[audit, "initial", 1]))):
            raise ValueError("Saved initial holdout differs from the original compiler receipt")
        manifest = dict(manifest, witnessed_recovered_executions=(initial.evidence,))
    primary={entry.role: entry.rows for entry in executions if entry.repetition==1}
    if not {'initial', 'selected'} <= primary.keys():
        raise ValueError('Saved audit needs an initial and selected execution')
    controls = {'frozen': primary['frozen']} if 'frozen' in primary else {}
    return AuditContext(audit, benchmark, primary['initial'], primary['selected'], snapshots,
                        controls, tuple(executions), manifest)


def independent_first_round(source, plan, binding, audit, benchmark, *, verify_parent=True):
    """Recover first-round attempts only when their individual independence is witnessed."""
    trust = source / 'trust'
    if (
        plan.get('scope') != 'development_only' or plan.get('model') != 'deepseek-flash'
        or plan.get('formal_data_used') is not False or plan.get('runs_formal_eval') is not False
        or json.loads((source / 'status.json').read_bytes())['status'] != 'completed'
        or plan.get('frozen')
        or audit not in {item['name'] for item in plan['audits']}
        or any(digest(trust / f'{name}.json') != binding[f'{name}_sha256'] for name in ('selection', 'events'))
    ):
        raise ValueError('Extended repetitions require the sealed completed development run')
    previous = plan.get('resume_from')
    if previous and verify_parent:
        from trustrsi.protocols.recovery import inspect_sealed_run

        inspect_sealed_run(previous, plan, ancestors=frozenset({source}))
    context = load_audit_context(trust, audit, benchmark, recovery_binding=previous)
    witnessed = frozenset(context.provenance.get('witnessed_recovered_executions', ()))
    if (not context.provenance.get('source_split_checked')
            or any(run.repetition != 1 or (run.reused and run.evidence not in witnessed)
                   for run in context.executions)):
        raise ValueError('Extended repetitions require independent first-round native grades')
    return context


def load_reconciled_manifests(binding, source, audits, *, ancestors=frozenset()):
    """Read an explicitly supplied legacy index and recheck its independent witnesses."""
    ref = binding.get("reconciled_index")
    if ref is None and binding.get('extend_audit_repeats') is True:
        from trustrsi.integrations.flashrsi import create_benchmark

        path = source / 'manifest.json'
        if source in ancestors or digest(path) != binding['manifest_sha256']:
            raise ValueError('Repeat extension source changed')
        plan = json.loads(path.read_bytes())
        first_round = {}
        for item in plan['audits']:
            name = item['name']
            if name not in audits:
                continue
            context = independent_first_round(source, plan, binding, name, create_benchmark(item['benchmark']))
            first_round[name] = {'task_ids': context.provenance['task_ids'],
                                 'executions': [{**r, 'reused': False} for r in context.provenance['executions']]}
        return first_round
    if ref is None:
        return {}
    path = Path(ref["path"])
    if digest(path) != ref["sha256"]:
        raise ValueError("Reconciliation index changed")
    index = json.loads(path.read_bytes())
    if (index.get("schema") != "trustrsi.reconciled-executions.v1"
            or Path(index["source"]).resolve() != source
            or index["manifest_sha256"] != binding["manifest_sha256"]):
        raise ValueError("Reconciliation index belongs to a different source")
    if set(index["audits"]).difference(audits):
        raise ValueError("Unknown reconciled audit")

    if source in ancestors:
        raise ValueError("Cyclic reconciliation lineage")
    inherited = {}
    if any(e.get("inherited") for m in index["audits"].values() for e in m["executions"]):
        previous = json.loads((source / "manifest.json").read_bytes()).get("resume_from")
        if not previous:
            raise ValueError("Inherited audit needs a sealed parent")
        parent = Path(previous["directory"]).resolve()
        if digest(parent / "manifest.json") != previous["manifest_sha256"]:
            raise ValueError("Parent reconciliation manifest changed")
        inherited = load_reconciled_manifests(previous, parent, audits, ancestors=ancestors | {source})
    used = set()
    for name, manifest in index["audits"].items():
        files = {p.name for p in (source / "trust").glob(f"{name}-*.json")}
        entries = manifest["executions"]
        if not files or {e["evidence"] for e in entries} != files or len(entries) != len(files):
            raise ValueError("Reconciliation must cover each partial execution exactly once")
        for entry in entries:
            if entry.get("inherited"):
                matches = [
                    {k: v for k, v in old.items() if k not in ("witnesses", "inherited")}
                    for old in inherited.get(name, {}).get("executions", ())
                    if old["evidence"] == entry["evidence"]
                ]
                current = {k: v for k, v in entry.items() if k != "inherited"}
                if (matches != [current] or digest(parent / "trust" / entry["evidence"]) != entry["sha256"]
                        or digest(source / "trust" / entry["evidence"]) != entry["sha256"]):
                    raise ValueError("Inherited audit differs from its previous native receipt")
                continue
            if not entry.get("witnesses"):
                raise ValueError("Missing independent execution witnesses")
            for witness in entry["witnesses"]:
                path = (source / witness["file"]).resolve()
                if not path.is_relative_to(source):
                    raise ValueError("Execution witness outside its source run")
                parts = path.relative_to(source).parts
                category = parts[0] if parts else ""
                sdk_receipt = (index.get("reconciler") == "tau-text" and category == "provider-messages"
                               and len(parts) == 2 and re.fullmatch(
                                   re.escape(Path(entry["evidence"]).stem) + r"-[0-9]{6}-native-[0-9]{4}\.json", parts[1],
                               ))
                if category != "invocations" and not category.startswith("environment-") and not sdk_receipt:
                    raise ValueError("Expected an invocation or native environment receipt")
                if path in used or not path.is_file() or digest(path) != witness["sha256"]:
                    raise ValueError("Invalid or reused execution witness")
                used.add(path)
    return index["audits"]
