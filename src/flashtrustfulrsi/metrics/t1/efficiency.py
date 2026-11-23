"""Separate measured audit-rollout cost from native utility."""

from math import isfinite

from .aggregation import primary_pair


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
