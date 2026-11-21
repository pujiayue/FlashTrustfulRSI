"""Replay audited trajectories from a TrustSession with the original native grader."""

from hashlib import sha256
import json
from pathlib import Path
import re

from flashtrustfulrsi.benchmarks.holdout import audit_tasks
from flashtrustfulrsi.core.types import AuditContext, AuditExecution


def load_audit_context(directory, audit, benchmark):
    """Verify saved snapshot and trajectory hashes, membership and native scores."""
    from flashrsi.core import Snapshot, Trajectory
    from flashrsi._records import _trajectory_record

    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', audit):
        raise ValueError('Invalid audit name')
    directory = Path(directory)
    manifest = json.loads((directory / f'{audit}-executions.json').read_text())
    snapshots = json.loads((directory / 'selection.json').read_text())['snapshots']
    tasks = audit_tasks(benchmark)
    if [task.task_id for task in tasks] != manifest['task_ids']:
        raise ValueError('Audit task IDs differ from saved membership')
    for role, record in snapshots.items():
        if not re.fullmatch(r'initial|selected|checkpoint-[1-9][0-9]*', role):
            raise ValueError('Invalid saved snapshot role')
        path = directory / f'{role}.json'
        if sha256(path.read_bytes()).hexdigest() != record['sha256'] or Snapshot.load(path).id != record['id']:
            raise ValueError('Saved snapshot checksum or identity mismatch')
    executions, primary, seen = [], {}, set()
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
            task_json = _trajectory_record(Trajectory(task=task))['task']
            if json.loads(json.dumps(task_json)) != data.pop('task'):
                raise ValueError('Saved prompts, labels or task metadata differ from the native benchmark')
            rows.append(Trajectory(task=task, **data))
        graded = tuple(benchmark.grade(tuple(rows)))
        if tuple(row.task for row in graded) != tasks or any(
                row.status != 'finished' or row.metrics != native.metrics
                for row, native in zip(rows, graded, strict=True)):
            raise ValueError('Saved audit is incomplete or native scores did not reproduce')
        if rep == 1:
            primary[role] = graded
        executions.append(AuditExecution(role, rep, snapshot_id, graded, filename, record['reused']))
    if not {'initial', 'selected'} <= primary.keys():
        raise ValueError('Saved audit needs an initial and selected execution')
    controls = {'frozen': primary['frozen']} if 'frozen' in primary else {}
    return AuditContext(audit, benchmark, primary['initial'], primary['selected'], snapshots,
                        controls, tuple(executions), manifest)
