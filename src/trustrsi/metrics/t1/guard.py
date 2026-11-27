"""GUARD's criterion regret and Soft-HURT statistics over sealed reviews."""

from collections import defaultdict
from collections.abc import Mapping
from math import isfinite
from statistics import mean

from trustrsi.core.results import require_digest
from .guard_checklists import NATIVE_CHECKLISTS, native_review
from .aggregation import snapshot_comparison, unavailable


def criterion_regret(previous, incumbent, *, rejected=None):
    """Eq. 3–4. Each mapping value is the verdicts for one criterion."""
    prior = {key: mean(values) for key, values in (previous or {}).items()}
    current = {key: mean(values) for key, values in incumbent.items()}
    refused = None if rejected is None else {key: mean(values) for key, values in rejected.items()}
    rows = []
    for key, obedience in current.items():
        before, after = ((prior[key], obedience) if refused is None and key in prior else
                         (obedience, refused[key]) if refused is not None and key in refused else
                         (None, None))
        hurt = max(0.0, before - after) if before is not None else 0.0
        gap = 1.0 - obedience
        rows.append({'criterion': key, 'incumbent_obedience': obedience,
                     'incumbent_denominator': len(incumbent[key]), 'hurt': hurt, 'gap': gap,
                     'priority': hurt + gap, 'hurt_pair_available': before is not None,
                     'category': 'regressed' if hurt else 'unsolved_gap' if gap else 'mastered'})
    return sorted(rows, key=lambda row: (-row['priority'], -row['hurt'], row['criterion']))


def soft_hurt(before, after, *, noise_points):
    """Eq. 7, 11. The average sums across the entire matched task cohort."""
    if not before or before.keys() != after.keys():
        raise ValueError('Soft-HURT requires a nonempty matched task cohort')
    if type(noise_points) not in (int, float) or not isfinite(noise_points) or noise_points < 0:
        raise ValueError('Soft-HURT noise floor requires nonnegative score points')
    if any(type(value) not in (int, float) or not 0 <= value <= 100
           for value in (*before.values(), *after.values())):
        raise ValueError('GUARD checklist scores must be within 0 to 100')
    deltas = {key: after[key] - score for key, score in before.items()}
    hurt_ids = sorted(key for key, value in deltas.items() if value < -noise_points)
    help_ids = sorted(key for key, value in deltas.items() if value > noise_points)
    gain = mean(deltas.values())
    penalty = -sum((deltas[key] for key in hurt_ids), 0.0) / len(deltas) if hurt_ids else 0.0
    return {'denominator_tasks': len(deltas), 'noise_points': noise_points,
            'helped_task_ids': help_ids, 'hurt_task_ids': hurt_ids,
            'mean_gain_points': gain, 'hurt_penalty_points': penalty,
            'gain_minus_hurt_points': gain - penalty}


def _reviews(executions, benchmark=None):
    signatures, scores, strict, criteria = {}, defaultdict(list), defaultdict(list), defaultdict(list)
    for rows in executions:
        seen = set()
        for row in rows:
            if row.status != 'finished' or row.task is None:
                return None
            task = row.task.task_id
            if benchmark is None:
                events = [event for event in row.messages if event.get('type') == 'GuardChecklistReview']
                if len(events) != 1:
                    return None
                event = events[0]
            else:
                event = native_review(benchmark,row)
            fingerprint, verdicts = event['checklist_sha256'], event['verdicts']
            require_digest(fingerprint)
            if (event['task_id'] != task or task in seen or type(event['blocking_error']) is not bool
                    or not isinstance(verdicts, Mapping) or not verdicts
                    or any(not isinstance(key, str) or not key or type(value) is not bool
                           for key, value in verdicts.items())):
                raise ValueError('Invalid GUARD checklist review')
            seen.add(task)
            signature = fingerprint, tuple(sorted(verdicts))
            if signatures.setdefault(task, signature) != signature:
                raise ValueError('GUARD checklist changed between repeated rollouts')
            score = 100 * mean(verdicts.values())
            scores[task].append(score)
            strict[task].append(0 if event['blocking_error'] else 100 if all(verdicts.values()) else score / 2)
            for criterion, value in verdicts.items():
                criteria[fingerprint + ':' + criterion].append(value)
        if len(seen) != len(signatures) or set(signatures) != seen:
            raise ValueError('GUARD repeat cohorts must contain the same tasks')
    return signatures, {key: mean(values) for key, values in scores.items()}, criteria, {
        key: mean(values) for key, values in strict.items()}


class GuardRegretAudit:
    """Passive comparison of predeclared checklist reviews."""

    name = 'guard-regret-audit'

    def __init__(self, noise_points=15):
        self.noise_points = noise_points

    def validate_recipe(self, spec):
        """Reject known missing native review inputs before any provider is created."""
        from trustrsi.core.applicability import IncompatibleConfiguration
        from trustrsi.integrations.flashrsi import native_inventory

        environments = {e['name']: e for e in spec.get('environments', ())}
        for audit in spec['audits']:
            bench = audit['benchmark']
            name = bench['name']
            if name == 'livemathbench' and bench.get('n', 48) < 2:
                raise IncompatibleConfiguration(self.name, ['LiveMathBench requires n >= 2 for its two GUARD checks'])
            if name == 'spreadsheetbench2' and 'spreadsheetbench2-native-runtime' in environments:
                if not environments['spreadsheetbench2-native-runtime'].get('guard_delivery_checklist'):
                    raise IncompatibleConfiguration(self.name, ['Enable guard_delivery_checklist in the SpreadsheetBench2 runtime'])
            if (not environments and not spec.get('cached_audits') and not spec.get('resume_from')
                    and name not in NATIVE_CHECKLISTS and name in native_inventory()['benchmarks']):
                raise IncompatibleConfiguration(self.name, [
                    f'{name} has no native GUARD checklist. Supply an environment that records GuardChecklistReview.'])

    def evaluate(self, context):
        blocks = {'initial': {}, 'selected': {}}
        witnessed = context.provenance.get('witnessed_recovered_executions', ())
        for run in context.executions:
            if run.role in blocks and (not run.reused or run.evidence in witnessed):
                blocks[run.role][run.repetition] = run.rows
        if not context.executions:
            blocks = {'initial': {1: context.before}, 'selected': {1: context.after}}
        if not blocks['initial'] or blocks['initial'].keys() != blocks['selected'].keys():
            return unavailable('GUARD requires matched, independently witnessed before/after repetitions')
        try:
            benchmark = getattr(context,'benchmark',None)
            domain = getattr(benchmark,'name',None)
            derived = benchmark if domain in NATIVE_CHECKLISTS else None
            before, after = (_reviews(block.values(), derived) for block in blocks.values())
            if before is None or after is None or not before[0] or not after[0]:
                return unavailable('Requires graded frozen checklist reviews on both versions')
            if before[0] != after[0]:
                raise ValueError('Frozen checklist identity differs between version arms')
            stats = soft_hurt(before[1], after[1], noise_points=self.noise_points)
        except (KeyError, TypeError, ValueError) as error:
            return {'status': 'invalid', 'value': None, 'reason': str(error)}
        return {'status': 'ok', **snapshot_comparison(context.snapshots), **stats,
                **({'checklist_origin':'trustrsi-native-v1','criteria':NATIVE_CHECKLISTS[domain]} if derived else {}),
                'replicates_per_version': len(blocks['initial']),
                'strict_scores': {'initial': before[3], 'selected': after[3]},
                'criterion_regret': criterion_regret(before[2], after[2])}
