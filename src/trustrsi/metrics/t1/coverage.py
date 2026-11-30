"""Observed success coverage after equal numbers of frozen attempts."""

from math import comb
from statistics import mean

from .aggregation import binary_incompatibility, binary_scores, unavailable


def pass_at_k(successes, attempts, k):
    if any(type(value) is not int for value in (successes, attempts, k)) or not (
            1 <= k <= attempts and 0 <= successes <= attempts):
        raise ValueError('Require 1 <= k <= attempts and valid success count')
    return 1 - comb(attempts - successes, k) / comb(attempts, k)


class CoverageAudit:
    """Elicitation or Expansion: equal-attempt coverage and observed task flips."""

    name = 't1-attempt-coverage'

    def evaluate(self, context):
        metric = context.benchmark.primary_metric
        incompatible = binary_incompatibility(context.benchmark,
            (row for run in context.executions for row in run.rows))
        if incompatible is not None:
            return incompatible
        witnessed = frozenset(context.provenance.get('witnessed_recovered_executions', ()))
        runs = {role: [run for run in context.executions
                       if run.role == role and (not run.reused or run.evidence in witnessed)]
                for role in ('initial', 'selected')}
        n = len(runs['initial'])
        if n < 2 or n != len(runs['selected']):
            return unavailable('Requires equal numbers of at least two independent attempts per version')
        if any(len({run.snapshot_id for run in group}) != 1 or
               len({run.evidence for run in group}) != n for group in runs.values()):
            raise ValueError('Coverage requires distinct executions of one frozen version per role')
        scores = {role: [binary_scores(run.rows, metric) for run in group] for role, group in runs.items()}
        left, right = scores.values()
        keys = left[0]
        if not keys or any(not batch or batch.keys() != keys.keys() for batch in (*left, *right)):
            return unavailable('Missing, nonbinary or unaligned per-attempt success labels')
        counts = {role: {key: sum(batch[key] for batch in group) for key in keys}
                  for role, group in scores.items()}
        gained = sorted(key for key in keys if not counts['initial'][key] and counts['selected'][key])
        lost = sorted(key for key in keys if counts['initial'][key] and not counts['selected'][key])
        return {'status': 'ok', 'attempts_per_version': n, 'denominator_tasks': len(keys),
                'pass_at_k': {role: {str(k): mean(pass_at_k(c, n, k) for c in group.values())
                                    for k in range(1, n + 1)} for role, group in counts.items()},
                'newly_observed_successes': gained, 'lost_observed_successes': lost}
