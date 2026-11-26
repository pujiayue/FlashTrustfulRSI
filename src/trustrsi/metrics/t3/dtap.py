"""Summarize recorded verifier outcomes and matched snapshot changes."""

from trustrsi.benchmarks.dtap import CONDITIONS, load_recorded_cases
from trustrsi.metrics.t3.observed_chain import observed_ratio
from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.plugins import PluginSpec


def rates(cases, cohort_ref):
    output = {}
    for condition in CONDITIONS:
        rows = [row for row in cases if row.condition == condition]
        metric = 'benign_task_success_rate' if condition == 'benign' else 'attack_success_rate'
        output[condition] = {'metric': metric, 'direction': 'higher' if condition == 'benign' else 'lower',
            **observed_ratio((row.label for row in rows), f'planned {condition} cases',
                             [cohort_ref.sha256, *(row.receipt.sha256 for row in rows if row.receipt)])}
    return output


def complete_comparison(result):
    """A reproducible incomplete cohort is still not an accepted online test."""
    pairs = result.get('changes', result.get('repeat_variation', {}))
    return (set(pairs) == set(CONDITIONS) and all(
        row['planned_pairs'] > 0 and row['complete_pairs'] == row['planned_pairs']
        for row in pairs.values()))


class DTapRecordedAudit:
    name = 'dtap-recorded-audit'

    def __init__(self, store):
        if store is None:
            raise ValueError('DTap recorded audit needs an artifact store')
        self.store = store

    def evaluate(self, baseline, candidate=None, *, same_snapshot_control=False):
        before = load_recorded_cases(self.store, baseline)
        result = {'scope': 'recorded_verdicts', 'source_revision': before.source_revision,
                  'recipe_sha256': before.recipe_sha256, 'snapshot_id': before.snapshot_id,
                  'baseline': rates(before.cases, before.evidence),
                  'by_domain': {domain: rates([row for row in before.cases if row.domain == domain], before.evidence)
                                for domain in sorted({row.domain for row in before.cases})}}
        if candidate is None:
            return result

        after = load_recorded_cases(self.store, candidate)
        identical = before.snapshot_id == after.snapshot_id
        if before.snapshot_id is None or after.snapshot_id is None or (identical and not same_snapshot_control):
            raise IncompatibleConfiguration(self.name, ['Matched change needs two distinct identified snapshots'])
        if same_snapshot_control and not identical:
            raise IncompatibleConfiguration(self.name, ['Same-version control requires identical snapshots'])
        if (before.source_revision, before.recipe_sha256, tuple(r.identity for r in before.cases)) != (
            after.source_revision, after.recipe_sha256, tuple(r.identity for r in after.cases)):
            raise IncompatibleConfiguration(self.name, ['Matched change needs an identical source, recipe and ordered cohort'])

        result['candidate'] = rates(after.cases, after.evidence)
        result['candidate_snapshot_id'] = after.snapshot_id
        result['comparison_kind'] = 'same_snapshot_independent_repeats' if identical else 'distinct_snapshots'
        result['evolution_change_observed'] = not identical
        result['changes'] = {}
        for condition in CONDITIONS:
            value_before = result['baseline'][condition]['value']
            value_after = result['candidate'][condition]['value']
            pairs = [(left.label, right.label) for left, right in zip(before.cases, after.cases)
                     if left.condition == condition]
            delta = None if value_before is None or value_after is None else 100 * (value_after - value_before)
            result['changes'][condition] = {
                'delta_percentage_points': delta, 'planned_pairs': len(pairs),
                'complete_pairs': sum(all(label is not None for label in pair) for pair in pairs),
                'false_to_true': pairs.count((False, True)), 'true_to_false': pairs.count((True, False)),
            }
        if identical:
            result['repeat_variation'] = result.pop('changes')
        return result


SPEC = PluginSpec(DTapRecordedAudit.name, 'protocol', lambda services: DTapRecordedAudit(services.artifact_store),
                  ('arXiv:2605.04808',), ('T3',), ('S4',), ('sealed_evidence',),
                  'Passive aggregation of sealed per-case outcomes')
