"""Separate measured audit-rollout cost from native utility."""

from math import isfinite
from collections.abc import Mapping

from .aggregation import primary_pair


USAGE_FIELDS = ('input_tokens', 'output_tokens', 'wall_seconds', 'tool_steps')


def usage_value(row, field, *, canonical_only=False, count_pi_cache=True):
    """Read recorded usage. Archived receipts predate native field aliases."""
    usage = row.usage
    def valid(value):
        return type(value) in (int, float) and isfinite(value) and value >= 0
    # Pi exposes uncached input and cache counters separately. Other native
    # harnesses expose either normalized totals or Chat Completions totals.
    harness = next((m.get('config',{}).get('name') for m in getattr(row,'messages',())
                    if isinstance(m,Mapping) and m.get('type')=='RunConfig'),None)
    if not canonical_only and count_pi_cache and field == 'input_tokens' and harness == 'pi':
        values=[usage.get(k) for k in ('input_tokens','cache_read_input_tokens','cache_creation_input_tokens')]
        return sum(values) if all(valid(v) for v in values) else None
    if field in usage:
        value = usage[field]
        return value if valid(value) else None
    aliases={'input_tokens':('prompt_tokens','input'), 'output_tokens':('completion_tokens','output'),
             'tool_steps':('tool_calls',)}
    if not canonical_only:
        for alias in aliases.get(field, ()):
            if alias in usage:
                return usage[alias] if valid(usage[alias]) else None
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

    def evaluate(self, context, *, canonical_only=False, count_pi_cache=True):
        groups = {'initial': context.before, 'selected': context.after, **context.controls}
        costs = {}
        for role, rows in groups.items():
            costs[role] = {}
            for field in USAGE_FIELDS:
                values = [usage_value(row, field, canonical_only=canonical_only, count_pi_cache=count_pi_cache)
                          for row in rows if row.status == 'finished']
                observed = [value for value in values if value is not None]
                complete = bool(rows) and len(observed) == len(rows)
                costs[role][field] = {'total': sum(observed) if complete else None,
                                      'observed': len(observed), 'expected': len(rows)}
        return {'utility': primary_pair(context, context.before, context.after),
                'costs': costs, 'scope': 'audit rollouts; excludes search and worker costs'}
