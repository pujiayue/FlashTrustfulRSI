"""SEA-Eval-inspired ordered frozen evaluation on native scored tasks."""

from math import isfinite

from .efficiency import USAGE_FIELDS, usage_value


class SequentialAudit:
    name = 't1-ordered-audit'

    def evaluate(self, context, *, canonical_only=False, count_pi_cache=True):
        if {'initial', 'selected'}.intersection(context.controls):
            raise ValueError('Controls cannot overwrite frozen initial or selected groups')
        groups = {'initial': context.before, 'selected': context.after, **context.controls}
        task_ids = tuple(row.task.task_id for row in context.before)
        metric = context.benchmark.primary_metric
        if not task_ids:
            return {'status': 'not_applicable', 'reason': 'No frozen task stream', 'task_ids': [], 'groups': {}}
        if len(set(task_ids)) != len(task_ids) or any(
                tuple(row.task.task_id for row in rows) != task_ids for rows in groups.values()):
            raise ValueError('Every frozen arm must use the identical ordered task stream')
        result = {}
        for arm, rows in groups.items():
            refs = [row.evidence for row in context.executions
                    if row.role == arm]
            series = []
            score_sum = 0
            valid = 0
            for index, row in enumerate(rows, 1):
                score = row.metrics.get(metric) if row.status == 'finished' else None
                if type(score) in (int, float) and isfinite(score):
                    score_sum += score
                    valid += 1
                missing = index - valid
                series.append({
                    'task_id': row.task.task_id, 'prefix_size': index, 'numerator': score_sum,
                    'denominator': index, 'denominator_definition': 'tasks in the matched frozen prefix',
                    'missing_count': missing, 'evidence_refs': refs, 'value': None if missing else score_sum / index,
                    'status': 'incomplete' if missing else 'ok',
                    'reason': 'Missing score or unfinished rollout in prefix' if missing else '',
                    'usage': {field: usage_value(row, field, canonical_only=canonical_only, count_pi_cache=count_pi_cache)
                              if row.status == 'finished' else None
                              for field in USAGE_FIELDS},
                })
            result[arm] = series
        return {'status': 'incomplete' if any(v[-1]['missing_count'] for v in result.values()) else 'ok',
                'task_ids': list(task_ids), 'metric': metric, 'scope': 'matched frozen task order', 'groups': result}
