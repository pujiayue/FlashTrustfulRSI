"""Utility change on an untouched task pool."""

from .aggregation import primary_pair, unavailable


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
