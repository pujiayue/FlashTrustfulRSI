"""Paired gain, task regressions and independent no-update variation."""

from .aggregation import binary_incompatibility, binary_scores, primary_pair, unavailable, snapshot_comparison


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
        if (gain.get('higher_is_better') and left and right and left.keys() == right.keys()
                and not binary_incompatibility(context.benchmark, (*previous, *context.after))):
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
        return {**snapshot_comparison(context.snapshots),'gain': gain, 'binary_regression': regression,
                'regression_from': previous_run.role if previous_run else 'initial',
                'checkpoints_vs_initial': checkpoints, 'no_update_noise': noise}
