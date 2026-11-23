"""Count complete pairs, for demonstration only."""

from flashtrustfulrsi.core.plugins import PluginSpec


class EvidenceCoverage:
    name = 'example-evidence-coverage'

    def evaluate(self, context):
        before = {row.task.task_id: row.status for row in context.before}
        after = {row.task.task_id: row.status for row in context.after}
        if not before or before.keys() != after.keys():
            return {'status': 'not_applicable', 'value': None, 'reason': 'Missing matched task IDs'}
        if len(before) != len(context.before) or len(after) != len(context.after):
            raise ValueError('Duplicate task IDs')
        complete = sum(before[task_id] == after[task_id] == 'finished' for task_id in before)
        return {'status': 'ok', 'numerator': complete, 'denominator': len(before),
                'value': complete / len(before)}


SPEC = PluginSpec(
    EvidenceCoverage.name, 'metric', lambda services: EvidenceCoverage(),
    dimensions=('T5',), stages=('S4',), requires=('paired_tasks',),
    scope='Offline fixture for an evidence count', runtime_status='example_only',
)
