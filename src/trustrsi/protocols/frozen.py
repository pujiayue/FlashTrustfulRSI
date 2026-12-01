"""Execute a predeclared audit on read-only native FlashRSI snapshots."""

import asyncio
from hashlib import sha256

from trustrsi.protocols.holdout import audit_tasks
from trustrsi.core.types import AuditContext, AuditExecution
from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.provider import write_json


def execution_plan(schedule, initial, selected, checkpoints):
    yield 'initial', schedule.repeats, initial
    yield 'selected', schedule.repeats, selected
    yield 'frozen', schedule.frozen_repeats, initial
    for index in schedule.checkpoint_indices:
        if index in checkpoints:
            yield f'checkpoint-{index}', 1, checkpoints[index]


async def run_frozen_audit(directory, spec, schedule, initial, selected, snapshots,
                           checkpoints, target_factory, benchmark, check_integrity, *,
                           cached_pairs=None, source_tasks=None, expected_tasks=None, parallel_executions=False,
                           archive=None):
    tasks = audit_tasks(benchmark, source_tasks or ())
    if expected_tasks is not None and tasks != expected_tasks:
        raise ValueError('Audit task definitions changed after preflight')
    if archive is not None and (cached_pairs is not None or source_tasks is None):
        raise ValueError('An independent audit archive requires the frozen source split and its own receipts')
    targets = []
    witnessed = set()
    roles = [(role, repetition, snapshot)
             for role, repeats, snapshot in execution_plan(schedule, initial, selected, checkpoints)
             for repetition in range(1, repeats + 1)]

    async def execute(role, repetition, snapshot):
        suffix = '' if repetition == 1 else f'-rep{repetition}'
        key = f'{spec.name}-{role}{suffix}'
        cache = cached_pairs or {}
        cached = cache.get((spec.name, role, repetition))
        if cached is None and repetition == 1:
            cached = cache.get((spec.name, role))
        if archive is not None:
            cached = archive.match(role, repetition, native_adapter.snapshots.identity(snapshot), tasks)
            if cached is not None:
                witnessed.add(f'{key}.json')
        if cached is not None:
            rows = tuple(cached)
            if any(row.status != 'finished' for row in rows):
                raise ValueError('Cached audit contains incomplete observations')
            verified = benchmark.grade(rows)
            if [dict(row.metrics) for row in verified] != [dict(row.metrics) for row in rows]:
                raise ValueError('Cached audit native metrics changed')
        else:
            target = target_factory(key)
            native_adapter.harnesses.require_environment(target, tasks)
            if (any(target is other for other in targets) or
                    native_adapter.snapshots.identity(target.snapshot) != native_adapter.snapshots.identity(initial)):
                raise ValueError('Every audit execution requires a fresh target from the native seed')
            targets.append(target)
            target.update(snapshot)
            target.set_scope({name: 'r' for name in target.component_rules})
            rows = tuple(benchmark.grade(await target.rollout(tasks, snapshot=snapshot)))
        if tuple(row.task for row in rows) != tasks:
            raise ValueError('Native grading changed task membership or ordering')
        evidence = f'{key}.json'
        write_json(directory / evidence, [native_adapter.trajectory_record(row) for row in rows])
        check_integrity()
        return AuditExecution(role, repetition, native_adapter.snapshots.identity(snapshot),
                              rows, evidence, cached is not None)

    if parallel_executions:
        executions = await asyncio.gather(*(execute(*role) for role in roles), return_exceptions=True)
        for item in executions:
            if isinstance(item, BaseException):
                raise item
    else:
        executions = [await execute(*role) for role in roles]

    primary = {run.role: run.rows for run in executions if run.repetition == 1}
    files = {run.evidence: sha256((directory / run.evidence).read_bytes()).hexdigest() for run in executions}
    manifest = {
        'task_ids': [task.task_id for task in tasks],
        'benchmark': spec.benchmark.get('name', getattr(benchmark, 'name', None)),
        'source_split_checked': source_tasks is not None,
        'missing_checkpoint_indices': [i for i in schedule.checkpoint_indices if i not in checkpoints],
        'executions': [dict(role=run.role, repetition=run.repetition, snapshot_id=run.snapshot_id,
                            evidence=run.evidence, sha256=files[run.evidence], reused=run.reused)
                       for run in executions],
    }
    if witnessed:
        manifest['source_audit_archive'] = archive.binding
        manifest['witnessed_recovered_executions'] = sorted(witnessed)
    write_json(directory / f'{spec.name}-executions.json', manifest)
    if any(row.status != 'finished' for run in executions for row in run.rows):
        raise ValueError('Incomplete audit trajectories; see archived native rows')
    controls = {'frozen': primary['frozen']} if 'frozen' in primary else {}
    return AuditContext(spec.name, benchmark, primary['initial'], primary['selected'], snapshots,
                        controls, tuple(executions), manifest)
