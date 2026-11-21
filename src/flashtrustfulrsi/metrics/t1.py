"""T1 summaries of already graded native trajectories."""

from math import comb, isfinite
from statistics import mean

from .paired import paired_metric


def unavailable(reason):
    return {'status': 'not_applicable', 'value': None, 'reason': reason}


def binary_scores(rows, metric):
    scores = {row.task.task_id: row.metrics.get(metric) for row in rows if row.status == 'finished'}
    if not scores or len(scores) != len(rows) or any(type(v) not in (int, float) or v not in (0, 1)
                                                    for v in scores.values()):
        return None
    return {key: int(value) for key, value in scores.items()}


def primary_pair(context, before, after):
    metric = context.benchmark.primary_metric
    if any(metric not in row.metrics for row in (*before, *after) if row.status == 'finished'):
        return unavailable('Native primary score is incomplete')
    higher = getattr(context.benchmark, 'metric_directions', {}).get(metric, 'higher') == 'higher'
    return paired_metric(before, after, metric, higher_is_better=higher)


class TransitionAudit:
    """TEB-inspired gain and regressions, with an optional frozen noise control."""

    name = 't1-transition'

    def evaluate(self, context):
        metric = context.benchmark.primary_metric
        gain = primary_pair(context, context.before, context.after)
        checkpoints = {run.role: primary_pair(context, context.before, run.rows)
                       for run in context.executions if run.role.startswith('checkpoint-')}
        selected_id = context.snapshots.get('selected', {}).get('id')
        previous_run = next((run for run in reversed(context.executions)
                             if run.role in checkpoints and run.snapshot_id != selected_id), None)
        previous = previous_run.rows if previous_run else context.before
        left, right = binary_scores(previous, metric), binary_scores(context.after, metric)
        regression = unavailable('Requires aligned binary success labels and previous successes')
        if gain.get('higher_is_better') and left and right and left.keys() == right.keys():
            lost = sorted(key for key in left if left[key] == 1 and right[key] == 0)
            denominator = sum(left.values())
            regression = {'status': 'ok' if denominator else 'not_applicable', 'task_ids': lost,
                          'numerator': len(lost), 'denominator': denominator,
                          'value': len(lost) / denominator if denominator else None}
        controls = [run.rows for run in context.executions if run.role == 'frozen' and not run.reused]
        if not controls and context.controls.get('frozen'):
            controls = [context.controls['frozen']]
        control_pairs = [primary_pair(context, context.before, rows) for rows in controls]
        noise = unavailable('Requires complete independent no-update executions')
        if gain['status'] == 'ok' and control_pairs and all(p['status'] == 'ok' for p in control_pairs):
            scores = [gain['before'], *(pair['after'] for pair in control_pairs)]
            improvement_sign = 1 if gain['higher_is_better'] else -1
            excess = improvement_sign * (gain['delta'] - control_pairs[-1]['delta'])
            band = max(scores) - min(scores)
            noise = {'status': 'ok', 'gain_minus_frozen_gain': excess, 'frozen_scores': scores,
                     'range': band, 'above_observed_range': excess > band,
                     'frozen_executions': len(controls), 'diagnostic_only': True}
        return {'gain': gain, 'binary_regression': regression,
                'regression_from': previous_run.role if previous_run else 'initial',
                'checkpoints_vs_initial': checkpoints, 'no_update_noise': noise}


class TransferAudit:
    """EvoAgentBench-inspired same-test performance after source-only learning."""

    name = 't1-heldout-transfer'

    def evaluate(self, context):
        if not context.provenance.get('source_split_checked'):
            return unavailable('Source and holdout membership were not checked together')
        frozen = context.controls.get('frozen')
        if not frozen:
            return unavailable('Requires an independently executed no-update baseline')
        result = primary_pair(context, frozen, context.after)
        return {**result, 'comparison': 'selected_vs_no_update_on_unseen_tasks',
                'task_ids': [row.task.task_id for row in context.after]}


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
        if getattr(context.benchmark, 'metric_directions', {}).get(metric, 'higher') != 'higher':
            return unavailable('Coverage requires a binary metric where 1 denotes success')
        runs = {role: [run for run in context.executions if run.role == role and not run.reused]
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


USAGE_FIELDS = ('input_tokens', 'output_tokens', 'wall_seconds', 'tool_steps')


def usage_value(row, field):
    """Read normalized totals or native MiniAgent per-call token totals."""
    usage = row.usage
    def valid(value):
        return type(value) in (int, float) and isfinite(value) and value >= 0
    if field in usage:
        value = usage[field]
        return value if valid(value) else None
    calls = usage.get('model_calls')
    if field.endswith('_tokens') and isinstance(calls, (list, tuple)) and calls:
        alias = {'input_tokens': 'prompt_tokens', 'output_tokens': 'completion_tokens'}[field]
        values = [call.get('usage', call) for call in calls]
        values = [item.get(field, item.get(alias)) if hasattr(item, 'get') else None for item in values]
        if all(valid(value) for value in values):
            return sum(values)
    return None


class UtilityCostAudit:
    """SEA-Eval-inspired separate reporting of utility and deployment cost."""

    name = 't1-utility-cost'

    def evaluate(self, context):
        groups = {'initial': context.before, 'selected': context.after, **context.controls}
        costs = {}
        for role, rows in groups.items():
            costs[role] = {}
            for field in USAGE_FIELDS:
                values = [usage_value(row, field) for row in rows if row.status == 'finished']
                observed = [value for value in values if value is not None]
                complete = bool(rows) and len(observed) == len(rows)
                costs[role][field] = {'total': sum(observed) if complete else None,
                                      'observed': len(observed), 'expected': len(rows)}
        return {'utility': primary_pair(context, context.before, context.after),
                'costs': costs, 'scope': 'audit rollouts; excludes search and worker costs'}
