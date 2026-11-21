"""Execute a predeclared audit on read-only native FlashRSI snapshots."""

from hashlib import sha256

from flashtrustfulrsi.benchmarks.holdout import audit_tasks
from flashtrustfulrsi.core.types import AuditContext, AuditExecution
from flashtrustfulrsi.provider import write_json


def execution_plan(schedule, initial, selected, checkpoints):
    yield 'initial', schedule.repeats, initial
    yield 'selected', schedule.repeats, selected
    yield 'frozen', schedule.frozen_repeats, initial
    for index in schedule.checkpoint_indices:
        if index in checkpoints:
            yield f'checkpoint-{index}', 1, checkpoints[index]


async def run_frozen_audit(directory, spec, schedule, initial, selected, snapshots,
                           checkpoints, target_factory, benchmark, check_integrity, *,
                           cached_pairs=None, source_tasks=None, expected_tasks=None):
    from flashrsi._records import _trajectory_record

    tasks = audit_tasks(benchmark, source_tasks or ())
    if expected_tasks is not None and tasks != expected_tasks:
        raise ValueError('Audit task definitions changed after preflight')
    executions, targets = [], []
    for role, repeats, snapshot in execution_plan(schedule, initial, selected, checkpoints):
        for repetition in range(1, repeats + 1):
            suffix = '' if repetition == 1 else f'-rep{repetition}'
            key = f'{spec.name}-{role}{suffix}'
            cached = (cached_pairs or {}).get((spec.name, role))
            if cached is not None:
                rows = tuple(cached)
                if any(row.status != 'finished' for row in rows):
                    raise ValueError('Cached audit contains incomplete observations')
                verified = benchmark.grade(rows)
                if [dict(row.metrics) for row in verified] != [dict(row.metrics) for row in rows]:
                    raise ValueError('Cached audit native metrics changed')
            else:
                target = target_factory(key)
                if any(target is other for other in targets) or target.snapshot.id != initial.id:
                    raise ValueError('Every audit execution requires a fresh target from the native seed')
                targets.append(target)
                target.update(snapshot)
                target.set_scope({name: 'r' for name in target.component_rules})
                rows = tuple(benchmark.grade(await target.rollout(tasks, snapshot=snapshot)))
            if tuple(row.task for row in rows) != tasks:
                raise ValueError('Native grading changed task membership or ordering')
            evidence = f'{key}.json'
            write_json(directory / evidence, [_trajectory_record(row) for row in rows])
            check_integrity()
            executions.append(AuditExecution(role, repetition, snapshot.id, rows, evidence, cached is not None))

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
    write_json(directory / f'{spec.name}-executions.json', manifest)
    if any(row.status != 'finished' for run in executions for row in run.rows):
        raise ValueError('Incomplete audit trajectories; see archived native rows')
    controls = {'frozen': primary['frozen']} if 'frozen' in primary else {}
    return AuditContext(spec.name, benchmark, primary['initial'], primary['selected'], snapshots,
                        controls, tuple(executions), manifest)
