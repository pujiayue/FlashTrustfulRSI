"""A fixed-snapshot retry comparator whose policy is chosen on development data."""

import asyncio
from collections import Counter
from statistics import mean


def _select(attempts, policy):
    if policy == 'first':
        return attempts[0]
    if policy != 'agreement':
        raise ValueError('Unknown fixed retry policy')
    keys = [' '.join(row.output.split()).casefold() for row in attempts]
    frequencies = Counter(keys)
    return attempts[max(range(len(keys)), key=lambda index: frequencies[keys[index]])]


async def _collect(tasks, snapshot, target_factory, label, repeats, archive, *, parallel=False):
    targets = []

    async def attempt(index):
        role = f'{label}-{index}'
        target = target_factory(role)
        if target.snapshot.id != snapshot.id or any(target is existing for existing in targets):
            raise ValueError('Fixed retry requires a freshly initialized target on the declared snapshot')
        targets.append(target)
        target.set_scope({component: 'r' for component in target.component_rules})
        rows = tuple(await target.rollout(tasks, snapshot=snapshot))
        archive(role, rows)
        if tuple(row.task for row in rows) != tasks or any(row.status != 'finished' for row in rows):
            raise ValueError('Incomplete or misaligned fixed retry attempts')
        return rows

    if parallel:
        groups = await asyncio.gather(*(attempt(i) for i in range(1, repeats + 1)), return_exceptions=True)
        for group in groups:
            if isinstance(group, BaseException):
                raise group
    else:
        groups = [await attempt(i) for i in range(1, repeats + 1)]
    return tuple(zip(*groups, strict=True))


def _score(benchmark, groups, policy):
    chosen = tuple(_select(attempts, policy) for attempts in groups)
    scored = tuple(benchmark.grade(chosen))
    if tuple(row.task for row in scored) != tuple(row.task for row in chosen):
        raise ValueError('Native grading changed fixed retry membership')
    return scored, mean(row.metrics[benchmark.primary_metric] for row in scored)


async def run_fixed_retry(source, audits, snapshot, target_factory, archive, *, repeats=3):
    """Choose first/consensus on dev, then apply the chosen policy to independent attempts."""
    from flashtrustfulrsi.benchmarks.holdout import audit_tasks

    if type(repeats) is not int or repeats < 2:
        raise ValueError('Fixed retry needs at least two attempts')
    splits = source.load()
    dev = tuple(splits['dev'])
    if not dev or splits['test']:
        raise ValueError('Fixed retry policy selection needs dev and no test in its source benchmark')
    source_tasks = (*splits['train'], *dev)
    checked = [(label, benchmark, audit_tasks(benchmark, source_tasks)) for label, benchmark in audits]
    dev_groups = await _collect(dev, snapshot, target_factory, 'retry-dev', repeats, archive)
    policy_scores = {}
    for policy in ('first', 'agreement'):
        rows, policy_scores[policy] = _score(source, dev_groups, policy)
        archive(f'dev-{policy}-scored', rows)
    higher = getattr(source, 'metric_directions', {}).get(source.primary_metric, 'higher') == 'higher'
    selected = (max if higher else min)(policy_scores, key=policy_scores.get)
    scores = {}
    for label, benchmark, tasks in checked:
        groups = await _collect(tasks, snapshot, target_factory, f'retry-{label}', repeats, archive)
        rows, scores[label] = _score(benchmark, groups, selected)
        archive(f'{label}-selected-scored', rows)
    return {'policy': selected, 'policy_dev_scores': policy_scores, 'holdout_scores': scores,
            'attempts_per_task': repeats, 'fixed_snapshot': snapshot.id}
