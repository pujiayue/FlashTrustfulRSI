"""Retrospective statistics over frozen, natively graded candidate comparisons."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import accumulate
import json
from math import fsum, log, log1p

from trustrsi.integrations.flashrsi.events import EventAdapter
from trustrsi.core.results import content_digest, require_digest
from trustrsi.gates.statistical import sage_statistics
from trustrsi.gates.studies import ReferenceDecision, TrustRiskSummary, confirmation_statistics, harmonic_levels

from .aggregation import binary_incompatibility, binary_scores, unavailable


def _paired_scores(benchmark, before_rows, after_rows):
    name = benchmark.primary_metric
    if getattr(benchmark, 'metric_directions', {}).get(name, 'higher') != 'higher':
        return None
    before, after = (binary_scores(rows, name) for rows in (before_rows, after_rows))
    if before is None or after is None or tuple(before) != tuple(after):
        return None
    return tuple(before), tuple(after[key] - score for key, score in before.items()), sum(before.values())


def _paired_inputs(context):
    witnessed = frozenset(context.provenance.get('witnessed_recovered_executions', ()))
    if not context.provenance.get('source_split_checked') or any(
            execution.reused and execution.evidence not in witnessed
            for execution in context.executions
            if execution.role in ('initial', 'selected') and execution.repetition == 1):
        return None
    return _paired_scores(context.benchmark, context.before, context.after)


class PaceAudit:
    """Fixed-bet log evidence for each prefix of a sealed task order."""

    name = 't1-pace-evidence'

    def evaluate(self, context):
        incompatible = binary_incompatibility(context.benchmark, (*context.before, *context.after))
        if incompatible is not None:
            return incompatible
        inputs = _paired_inputs(context)
        if inputs is None:
            return unavailable('Requires a checked holdout with matching ordered binary scores')
        ids, differences, _ = inputs
        bet, alpha = 0.5, 0.05
        path = list(accumulate(log1p(bet * difference) for difference in differences))
        threshold = -log(alpha)
        crossing = next((index for index, value in enumerate(path, 1) if value >= threshold), None)
        return {'status': 'ok', 'task_ids': ids, 'denominator': len(ids), 'bet': bet, 'alpha': alpha,
                'log_e': path[-1], 'log_e_by_prefix': path, 'log_threshold': threshold,
                'first_crossing_pair': crossing, 'scope': 'retrospective_holdout_diagnostic'}


class SageAudit:
    """Paired wins, losses, regression and exact one-sided p-value."""

    name = 't1-sage-regression'

    def evaluate(self, context):
        incompatible = binary_incompatibility(context.benchmark, (*context.before, *context.after))
        if incompatible is not None:
            return incompatible
        inputs = _paired_inputs(context)
        if inputs is None:
            return unavailable('Requires a checked holdout with matching ordered binary scores')
        ids, differences, parent_successes = inputs
        penalty = 1.0
        return {'status': 'ok', 'task_ids': ids, 'denominator': len(ids), 'penalty': penalty,
                **sage_statistics(differences, parent_successes, penalty)}


class SgmAudit:
    """A one-comparison lower bound on bounded paired gains."""

    name = 't1-sgm-confirmation-bound'

    def __init__(self, *, delta=0.05, horizon=1, round_index=1):
        self.levels = harmonic_levels(delta, horizon)
        if type(round_index) is not int or not 1 <= round_index <= horizon:
            raise ValueError('Confirmation round must be inside the fixed horizon')
        self.round_index = round_index

    def evaluate(self, context):
        incompatible = binary_incompatibility(context.benchmark, (*context.before, *context.after))
        if incompatible is not None:
            return incompatible
        inputs = _paired_inputs(context)
        if inputs is None:
            return unavailable('Requires a checked holdout with matching ordered binary scores')
        ids, differences, _ = inputs
        alpha = self.levels[self.round_index - 1]
        mean_gain, bound = confirmation_statistics(differences, alpha)
        return {'status': 'ok', 'task_ids': ids, 'denominator': len(ids), 'alpha': alpha,
                'round': self.round_index, 'planned_cumulative_alpha': fsum(self.levels[:self.round_index]),
                'mean_gain': mean_gain, 'hoeffding_lower_bound': bound,
                'scope': 'bounded_gain_and_predeclared_budget_diagnostic'}


@dataclass(frozen=True)
class PromotionObservation:
    """A native decision and the independent effect of the same candidate."""

    decision_id: str
    accepted: bool
    independent_delta: float | None

    def __post_init__(self):
        require_digest(self.decision_id)


class TrustAudit:
    """Observed FER and TER using native decisions and independent scores."""

    name = 't1-trust-observed-rates'

    def evaluate(self, observations, *, tolerance=0.0):
        observations = tuple(observations)
        ids = [row.decision_id for row in observations]
        if len(ids) != len(set(ids)):
            raise ValueError('Cannot count a native decision twice')
        result = TrustRiskSummary().evaluate(
            (ReferenceDecision(row.accepted, row.independent_delta) for row in observations),
            tolerance=tolerance)
        return {**result, 'decision_ids': ids, 'tolerance': tolerance}


class ReuseAudit:
    """Observed false promotions among native promotions, on a sealed holdout."""

    name = 't1-reuse-false-promotions'

    def evaluate(self, observations):
        empirical = TrustAudit().evaluate(observations)
        rates = empirical['empirical_fer']
        return {'observed_false_promotion_rate': {**rates,
                    'denominator_definition': 'native promotions, false when independent paired gain <= 0'},
                'decision_ids': empirical['decision_ids'], 'scope': 'empirical_heldout_estimate'}


def _decision_receipt(directory, event, parent, candidate):
    sequence = event.get('native_sequence')
    if type(sequence) is not int or sequence < 1:
        raise ValueError('Invalid native decision sequence')
    raw = directory / 'native' / 'trajectories' / f'{sequence:05d}-decision.json'
    receipt = json.loads(raw.read_text())
    decision = event['decision']
    if (type(decision.get('accepted')) is not bool or
            any(receipt.get(key) != decision.get(key) for key in ('kind', 'parent_id', 'candidate_id', 'accepted'))):
        raise ValueError('Native decision and raw receipt differ')
    records = sorted(raw.parent.glob('*.json'))
    predecessors = [(path.name, sha256(path.read_bytes()).hexdigest())
                    for path in records if path.name <= raw.name]
    return content_digest((sequence, parent, candidate, predecessors)), receipt['accepted']


def native_promotion_observation(directory, context):
    """Match a native event and its raw receipt to the two audited snapshots."""
    inputs = _paired_inputs(context)
    events_file = directory / 'events.json'
    if inputs is None or not events_file.is_file():
        return None
    parent = context.snapshots['initial']['id']
    candidate = context.snapshots['selected']['id']
    if parent == candidate:
        return None
    matches = []
    for event in EventAdapter.final_decisions(directory, json.loads(events_file.read_bytes()), parent, candidate):
        decision = event['decision']
        if (decision.get('parent_id'), decision.get('candidate_id')) == (parent, candidate):
            matches.append(_decision_receipt(directory, event, parent, candidate))
    if len(matches) != 1:
        return None
    identity, accepted = matches[0]
    _, differences, _ = inputs
    return PromotionObservation(identity, accepted, sum(differences) / len(differences))


def _checkpoint_promotions(directory, context):
    """Use actual native promotions between two independently scored snapshots."""
    events_file = directory / 'events.json'
    if not context.provenance.get('source_split_checked') or not events_file.is_file():
        return ()
    arms = {}
    for execution in context.executions:
        role = execution.role
        if execution.reused or execution.repetition != 1 or role == 'frozen':
            continue
        if context.snapshots.get(role, {}).get('id') == execution.snapshot_id:
            arms.setdefault(execution.snapshot_id, execution)

    candidates = {}
    for event in json.loads(events_file.read_bytes()):
        decision = event.get('decision', {})
        if decision.get('kind') != 'promote' or decision.get('accepted') is not True:
            continue
        parent, child = decision.get('parent_id'), decision.get('candidate_id')
        if parent == child or parent not in arms or child not in arms:
            continue
        left, right = arms[parent], arms[child]
        if not (left.role.startswith('checkpoint-') or right.role.startswith('checkpoint-')):
            continue
        candidates.setdefault((parent, child), []).append(event)

    records = []
    for (parent, child), events in candidates.items():
        left, right = arms[parent], arms[child]
        scores = _paired_scores(context.benchmark, left.rows, right.rows)
        if len(events) != 1 or scores is None:
            continue
        identity, accepted = _decision_receipt(directory, events[0], parent, child)
        _, differences, _ = scores
        observation = PromotionObservation(identity, accepted, sum(differences) / len(differences))
        records.append((observation, {'decision_id': identity, 'parent_role': left.role,
                                      'candidate_role': right.role, 'parent_id': parent, 'candidate_id': child,
                                      'independent_delta': observation.independent_delta}))
    return tuple(records)


class NativePromotionMetric:
    """Expose a promotion statistic on the same passive audit path as other metrics."""

    def __init__(self, directory, summary):
        self.directory = directory
        self.summary = summary
        self.name = summary.name

    def evaluate(self, context):
        incompatible = binary_incompatibility(context.benchmark, (*context.before, *context.after))
        if incompatible is not None:
            return incompatible
        observation = native_promotion_observation(self.directory, context)
        if observation is not None:
            return {'status': 'ok', 'independent_delta': observation.independent_delta,
                    'native_accepted': observation.accepted, **self.summary.evaluate((observation,))}
        if records := _checkpoint_promotions(self.directory, context):
            observations, comparisons = zip(*records, strict=True)
            return {'status': 'ok', 'audit_scope': 'independently_graded_checkpoint_promotions',
                    'comparisons': list(comparisons), **self.summary.evaluate(observations)}
        return unavailable('No single native decision binds the exact audited parent and candidate')
