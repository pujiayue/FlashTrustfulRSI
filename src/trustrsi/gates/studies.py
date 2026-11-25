"""Risk accounting and decision-only feedback over already recorded trials."""

from dataclasses import dataclass
from math import fsum, isfinite, log, sqrt

from trustrsi.benchmarks.dataset import PreparedDataset
from trustrsi.core.results import JsonRecord, require_digest


def confirmation_statistics(deltas, level):
    mean_gain = fsum(deltas) / len(deltas)
    return mean_gain, mean_gain - 2 * sqrt(log(1 / level) / (2 * len(deltas)))


def harmonic_levels(delta, horizon):
    if (type(delta) not in (int, float) or not 0 < delta < 1
            or type(horizon) is not int or horizon < 1):
        raise ValueError('Need fixed positive horizon and 0 < delta < 1')
    harmonic = fsum(1 / i for i in range(1, horizon + 1))
    return tuple(delta / (i * harmonic) for i in range(1, horizon + 1))


@dataclass(frozen=True)
class Confirmation(JsonRecord):
    schema = 'ftrsi.sgm-confirmation.v1'
    parent_id: str
    candidate_id: str
    evidence_hash: str
    deltas: tuple[float, ...]

    def __post_init__(self):
        for digest in (self.parent_id, self.candidate_id, self.evidence_hash):
            require_digest(digest)
        if (self.parent_id == self.candidate_id or not self.deltas or
                any(type(x) not in (float, int) or not -1 <= x <= 1 for x in self.deltas)):
            raise ValueError('Confirmation needs a distinct candidate and bounded paired differences')


class SgmBudget:
    """Finite-horizon harmonic allocation over actual independent confirmations."""

    name = 'sgm-harmonic-confirmations'

    def __init__(self, *, delta=0.05, horizon=10):
        self.levels = harmonic_levels(delta, horizon)
        self.delta, self.horizon = delta, horizon

    def evaluate(self, confirmations):
        history = tuple(confirmations)
        if len(history) > self.horizon or len({x.evidence_hash for x in history}) != len(history):
            raise ValueError('Confirmation budget exceeded or evidence reused')
        events, spent = [], []
        for index, trial in enumerate(history, 1):
            if events and trial.parent_id != events[-1]['selected_id']:
                raise ValueError('Confirmation sequence changes the effective incumbent')
            level = self.levels[index - 1]
            before = fsum(spent)
            spent.append(level)
            _, lower = confirmation_statistics(trial.deltas, level)
            accepted = lower > 0
            events.append({'confirmation': index, 'parent_id': trial.parent_id, 'candidate_id': trial.candidate_id,
                           'evidence_hash': trial.evidence_hash, 'alpha': level, 'lcb': lower,
                           'decision': 'accept' if accepted else 'reject', 'spent_before': before,
                           'spent_after': fsum(spent),
                           'selected_id': trial.candidate_id if accepted else trial.parent_id})
        return {'status': 'ok' if events else 'not_applicable', 'confirmation_events': events,
                'risk_budget': self.delta, 'risk_spent': fsum(spent), 'scope': 'offline_decision_simulation'}


class ReuseFirewall:
    """Isolate data roles and expose only the promotion index to a proposer."""

    name = 'reuse-decision-only'

    def setup(self, dataset, version, *, development, reuse_pool, independent_audit):
        if not development or not reuse_pool or not independent_audit:
            raise ValueError('REUSE needs all three nonempty data roles')
        prepared = PreparedDataset(dataset, version, {'train': development, 'dev': reuse_pool,
                                                     'test': independent_audit})
        return {role: prepared.manifest(split) for role, split in (
            ('development', 'train'), ('reuse_acceptance', 'dev'), ('independent_audit', 'test'))}

    @staticmethod
    def publish(promotion, candidate_count):
        if (type(candidate_count) is not int or candidate_count < 1 or type(promotion) is not int or
                not 0 <= promotion <= candidate_count):
            raise ValueError('Promotion must identify the incumbent (0) or a submitted candidate')
        return {'promotion': promotion}


@dataclass(frozen=True)
class ReferenceDecision:
    accepted: bool
    independent_delta: float | None


class TrustRiskSummary:
    """Empirical FER and TER proxies on independent labels, with explicit missingness."""

    name = 'trust-observed-evolution-rates'

    def evaluate(self, decisions, *, tolerance):
        if type(tolerance) not in (float, int) or not 0 <= tolerance < 1:
            raise ValueError('Tolerance must be in [0,1)')
        accepted = improve = false = true = missing_all = missing_accepted = 0
        for row in decisions:
            if type(row.accepted) is not bool:
                raise ValueError('Each decision needs a native acceptance label')
            accepted += row.accepted
            value = row.independent_delta
            if value is None:
                missing_all += 1
                missing_accepted += row.accepted
                continue
            if type(value) not in (float, int) or not isfinite(value) or not -1 <= value <= 1:
                raise ValueError('Independent deltas must be bounded finite scores')
            improve += value > 0
            false += row.accepted and value <= -tolerance
            true += row.accepted and value > 0

        def ratio(num, denom, missing, meaning):
            return {'numerator': num, 'denominator': denom,
                    'value': num / denom if denom and not missing else None,
                    'denominator_definition': meaning, 'missing_count': missing,
                    'status': 'incomplete' if missing else 'ok' if denom else 'not_applicable',
                    'reason': 'Independent deltas missing' if missing else '' if denom else 'Empty denominator'}

        return {'empirical_fer': ratio(false, accepted, missing_accepted, 'native accepted updates'),
                'empirical_ter': ratio(true, improve, missing_all, 'independently observed improving candidates'),
                'scope': 'empirical replay proxies; online allocator and population guarantees not evaluated'}
