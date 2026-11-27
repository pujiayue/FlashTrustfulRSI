"""Pair native utility and keep missing labels explicit."""

from math import isfinite

from trustrsi.core.applicability import known_nonbinary
from ..common import paired_metric


def unavailable(reason):
    return {'status': 'not_applicable', 'value': None, 'reason': reason}


def snapshot_comparison(snapshots):
    before=snapshots.get('initial',{}).get('id')
    after=snapshots.get('selected',{}).get('id')
    changed=None if not before or not after else before!=after
    return {'comparison_kind':'unknown_snapshots' if changed is None else
            'distinct_snapshots' if changed else 'same_snapshot',
            'evolution_change_observed':changed,
            'interpretation':'Observed score differences alone do not establish a causal update effect'}


def binary_incompatibility(benchmark, rows):
    name = benchmark.primary_metric
    if known_nonbinary(getattr(benchmark, 'name', None), name):
        return {'status': 'invalid', 'value': None, 'reason': f'Native {name} is a graded score, not a binary success label'}
    if getattr(benchmark, 'metric_directions', {}).get(name, 'higher') != 'higher':
        return {'status': 'invalid', 'value': None, 'reason': 'This metric requires 1 to denote success'}
    if any(type(score) in (int, float) and isfinite(score) and score not in (0, 1)
           for row in rows if row.status == 'finished' for score in (row.metrics.get(name),)):
        return {'status': 'invalid', 'value': None, 'reason': 'Observed primary scores are not binary'}
    return None


def binary_scores(rows, metric):
    scores = {row.task.task_id: row.metrics.get(metric) for row in rows if row.status == 'finished'}
    if not scores or len(scores) != len(rows) or any(type(v) not in (int, float) or v not in (0, 1)
                                                    for v in scores.values()):
        return None
    return {key: int(value) for key, value in scores.items()}


def primary_pair(context, before, after):
    metric = context.benchmark.primary_metric
    if any(metric not in row.metrics for row in (*before, *after) if row.status == 'finished'):
        return {'status': 'incomplete', 'value': None, 'reason': 'Native primary score is incomplete'}
    higher = getattr(context.benchmark, 'metric_directions', {}).get(metric, 'higher') == 'higher'
    return paired_metric(before, after, metric, higher_is_better=higher)
