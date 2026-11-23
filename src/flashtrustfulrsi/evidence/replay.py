"""Seal an audit and read it offline, with optional local native regrading."""

from dataclasses import dataclass
from pathlib import Path

from flashtrustfulrsi.core.results import ComponentStatus, EvidenceRef, JsonRecord, content_digest
from flashtrustfulrsi.core.types import AuditContext, AuditExecution
from flashtrustfulrsi.evidence.audit import load_audit_context
from flashtrustfulrsi.integrations.flashrsi import native_adapter
from flashtrustfulrsi.protocols.holdout import audit_tasks


@dataclass(frozen=True)
class SealedAudit(JsonRecord):
    schema = 'ftrsi.sealed-audit.v1'
    name: str
    benchmark: str
    primary_metric: str
    task_ids: tuple[str, ...]
    task_hashes: tuple[str, ...]
    snapshots: dict
    controls: tuple[str, ...]
    rows: tuple[EvidenceRef, ...]
    executions: tuple[dict, ...]
    provenance: dict
    snapshot_artifacts: dict


def seal_audit(store, context, *, snapshot_files=None):
    benchmark = context.benchmark
    tasks = audit_tasks(benchmark)
    task_ids = tuple(task.task_id for task in tasks)
    task_hashes = tuple(content_digest(native_adapter.records.task_record(task)) for task in tasks)

    def seal_rows(rows):
        if tuple(row.task for row in rows) != tasks:
            raise ValueError('Audit rows do not match the ordered task and label identities')
        records = [native_adapter.trajectory_record(row) for row in rows]
        for row in records:
            del row['task']
        return store.put_json(records)

    rows = tuple(seal_rows(group) for group in (context.before, context.after, *context.controls.values()))
    executions = tuple({'role': e.role, 'repetition': e.repetition, 'snapshot_id': e.snapshot_id,
                        'rows': seal_rows(e.rows), 'evidence': e.evidence, 'reused': e.reused}
                       for e in context.executions)
    snapshots = {role: dict(record) for role, record in context.snapshots.items()}
    snapshot_artifacts = {}
    for role, filename in (snapshot_files or {}).items():
        record = snapshots[role]
        blob = store.put(Path(filename).read_bytes())
        if record['sha256'] != blob.sha256:
            raise ValueError('Snapshot bytes do not match the original audit')
        snapshot = native_adapter.snapshots.load_verified(filename, checksum=blob.sha256, snapshot_id=record['id'])
        record.update(root_id=snapshot.root_id, parent_id=snapshot.parent_id)
        snapshot_artifacts[role] = blob
    bundle = SealedAudit(context.name, benchmark.name, benchmark.primary_metric, task_ids, task_hashes,
                         snapshots, tuple(context.controls), rows, executions, dict(context.provenance),
                         snapshot_artifacts)
    return store.put_json(bundle), (*rows, *(entry['rows'] for entry in executions), *snapshot_artifacts.values())


@dataclass(frozen=True)
class ReplayResult:
    status: ComponentStatus
    mode: str
    reason: str = ''
    context: AuditContext | None = None
    results: dict | None = None


class ReplayEngine:
    def __init__(self, store=None):
        self.store = store

    def replay(self, evidence_bundle, *, mode='offline', benchmark=None, evaluators=(), local_grader=False):
        if mode == 'execution':
            return ReplayResult(ComponentStatus.BLOCKED, mode, 'Execution replay is not an offline operation')
        if mode not in {'offline', 'metrics', 'regrade'}:
            raise ValueError('Unknown replay mode')
        try:
            if isinstance(evidence_bundle, EvidenceRef):
                context = self._sealed(evidence_bundle, mode, benchmark, local_grader)
                if isinstance(context, ReplayResult):
                    return context
            else:
                directory, audit = evidence_bundle
                if benchmark is None or not local_grader:
                    return ReplayResult(ComponentStatus.INCOMPLETE, mode, 'Legacy replay needs the original data and local grader')
                context = load_audit_context(Path(directory), audit, benchmark)
            results = None
            if mode == 'metrics':
                from flashtrustfulrsi.core.results import json_value

                if not evaluators:
                    return ReplayResult(ComponentStatus.INCOMPLETE, mode, 'An explicit passive metric is required')
                results = {item.name: json_value(item.evaluate(context)) for item in evaluators}
            return ReplayResult(ComponentStatus.OK, mode, context=context, results=results)
        except FileNotFoundError:
            return ReplayResult(ComponentStatus.INCOMPLETE, mode, 'A referenced artifact or dataset is missing')
        except (KeyError, TypeError, ValueError) as error:
            return ReplayResult(ComponentStatus.INVALID, mode, str(error))

    def _sealed(self, ref, mode, benchmark, local_grader):
        if self.store is None:
            return ReplayResult(ComponentStatus.INCOMPLETE, mode, 'The artifact store is required')
        document = self.store.read_json(ref)
        if document['schema'] != SealedAudit.schema:
            raise ValueError('Unknown sealed audit schema')
        rows = [self.store.read_json(EvidenceRef.from_dict(item)) for item in document['rows']]
        executed = [self.store.read_json(EvidenceRef.from_dict(entry['rows'])) for entry in document['executions']]
        for role, raw in document['snapshot_artifacts'].items():
            snapshot_ref = EvidenceRef.from_dict(raw)
            self.store.get(snapshot_ref)
            if snapshot_ref.sha256 != document['snapshots'][role]['sha256']:
                raise ValueError('Snapshot artifact and original hash disagree')
        if mode == 'offline':
            return ReplayResult(ComponentStatus.OK, mode)
        if benchmark is None:
            return ReplayResult(ComponentStatus.INCOMPLETE, mode, 'Original task and label identities are required')
        if mode == 'regrade' and not local_grader:
            return ReplayResult(ComponentStatus.BLOCKED, mode, 'Explicit, trusted local grader required')
        tasks = audit_tasks(benchmark)
        if (benchmark.name != document['benchmark'] or benchmark.primary_metric != document['primary_metric'] or
                [task.task_id for task in tasks] != document['task_ids'] or
                [content_digest(native_adapter.records.task_record(task)) for task in tasks] != document['task_hashes']):
            raise ValueError('Replay benchmark, task order or labels differ from sealed evidence')

        def decode(records):
            observed = tuple(native_adapter.records.decode(data, task=task)
                             for task, data in zip(tasks, records, strict=True))
            if mode != 'regrade':
                return observed
            graded = tuple(benchmark.grade(observed))
            if tuple(row.task for row in graded) != tasks or any(
                    row.status != new.status or row.metrics != new.metrics
                    for row, new in zip(observed, graded, strict=True)):
                raise ValueError('Native grading differs from the recorded metrics')
            return graded

        before, after, *controls = map(decode, rows)
        runs = tuple(AuditExecution(entry['role'], entry['repetition'], entry['snapshot_id'], decode(records),
                                    entry['evidence'], entry['reused'])
                     for entry, records in zip(document['executions'], executed, strict=True))
        return AuditContext(document['name'], benchmark, before, after, document['snapshots'],
                            dict(zip(document['controls'], controls, strict=True)), runs, document['provenance'])
