"""Offline, evidence-bound PACE and SAGE decisions."""

from dataclasses import dataclass
from math import comb, exp, fsum, isfinite, log1p, log
from types import MappingProxyType
from typing import Mapping

from trustrsi.core.results import JsonRecord, require_digest


@dataclass(frozen=True)
class PairedOutcome(JsonRecord):
    schema = 'ftrsi.candidate-outcome-pair.v1'
    task_id: str
    incumbent: int | None
    candidate: int | None

    def __post_init__(self):
        if not isinstance(self.task_id, str) or not self.task_id:
            raise ValueError('Pair requires a task ID')
        if any(x is not None and (type(x) is not int or x not in (0, 1)) for x in (self.incumbent, self.candidate)):
            raise ValueError('Gate requires a verified binary outcome or an explicit missing label')


@dataclass(frozen=True)
class CandidateReview(JsonRecord):
    schema = 'ftrsi.sealed-candidate-review.v1'
    parent_id: str
    candidate_id: str
    task_manifest_hash: str
    evidence_hash: str
    pairs: tuple[PairedOutcome, ...]
    pair_limit: int

    def __post_init__(self):
        for digest in (self.parent_id, self.candidate_id, self.task_manifest_hash, self.evidence_hash):
            require_digest(digest)
        pairs = tuple(self.pairs)
        object.__setattr__(self, 'pairs', pairs)
        if any(not isinstance(pair, PairedOutcome) for pair in pairs):
            raise TypeError('Use typed paired outcomes')
        if (self.parent_id == self.candidate_id or type(self.pair_limit) is not int or self.pair_limit <= 0
                or len(pairs) > self.pair_limit or len({pair.task_id for pair in pairs}) != len(pairs)):
            raise ValueError('Review needs distinct versions, unique tasks and a fixed pair budget')


@dataclass(frozen=True)
class GateDecision(JsonRecord):
    schema = 'ftrsi.candidate-gate-decision.v1'
    method: str
    candidate_id: str
    parent_id: str
    decision: str
    statistic: float | None
    threshold: float
    task_ids: tuple[str, ...]
    budget_before: int
    budget_after: int
    reason: str
    source_hash: str
    details: Mapping

    def __post_init__(self):
        for digest in (self.candidate_id, self.parent_id, self.source_hash):
            require_digest(digest)
        if self.decision not in ('accept', 'reject', 'abstain') or not self.reason:
            raise ValueError('Gate decisions require an outcome and a reason')
        if (self.budget_before - len(self.task_ids) != self.budget_after or self.budget_after < 0 or
                not isfinite(self.threshold) or (self.statistic is not None and not isfinite(self.statistic))):
            raise ValueError('Invalid gate budget or statistic')
        object.__setattr__(self, 'details', MappingProxyType(dict(self.details)))


def _decision(policy, review, decision, statistic, threshold, used, reason, details):
    return GateDecision(policy, review.candidate_id, review.parent_id, decision, statistic, threshold,
                        tuple(pair.task_id for pair in review.pairs[:used]), review.pair_limit,
                        review.pair_limit - used, reason, review.evidence_hash,
                        {**details, 'task_manifest_hash': review.task_manifest_hash})


def _unit(value, *, closed=False):
    return type(value) in (float, int) and (0 <= value <= 1 if closed else 0 < value < 1)


class Pace:
    """Algorithm 1 of PACE with a fixed betting fraction and finite replay budget."""

    name = 'pace-paired-decision'

    def __init__(self, *, alpha=0.05, bet=0.5):
        if not _unit(alpha) or type(bet) not in (int, float) or not 0 <= bet < 1:
            raise ValueError('Require 0 < alpha < 1 and 0 <= bet < 1')
        self.alpha, self.bet = alpha, bet

    def decide(self, review):
        threshold, score, used = -log(self.alpha), 0.0, 0
        wins = losses = ties = 0
        why, decision = 'pair_budget_or_stream_exhausted', 'reject'
        if not review.pairs:
            why, decision = 'no_evidence', 'abstain'
        for used, pair in enumerate(review.pairs, 1):
            if pair.incumbent is None or pair.candidate is None:
                why, decision = 'missing_binary_label', 'abstain'
                break
            diff = pair.candidate - pair.incumbent
            wins += diff == 1
            losses += diff == -1
            ties += diff == 0
            score += log1p(self.bet * diff)
            if score >= threshold:
                why, decision = 'e_threshold_crossed', 'accept'
                break
        return _decision(self.name, review, decision, score, threshold, used, why,
                         {'statistic_scale': 'log_e', 'wins': wins, 'losses': losses, 'ties': ties,
                          'alpha': self.alpha, 'bet': self.bet, 'scope': 'fixed_candidate_replay'})


def _binomial_upper(n, wins, probability):
    # The mode recurrences are unnecessary at fixture size, but keep large runs
    # away from the intermediate factorial overflow of comb(n, k) * p**k.
    from math import lgamma
    log_p, log_1mp = log(probability), log1p(-probability)
    if n < 80:
        return fsum(comb(n, k) * probability**k * (1 - probability)**(n-k) for k in range(wins, n+1))
    constant = lgamma(n+1)
    return min(1., fsum(exp(constant - lgamma(k+1) - lgamma(n-k+1) + k*log_p + (n-k)*log_1mp)
                        for k in range(wins, n+1)))


def sage_statistics(differences, incumbent_successes, penalty):
    differences = tuple(differences)
    wins, losses = differences.count(1), differences.count(-1)
    discordant = wins + losses
    return {
        'wins': wins, 'losses': losses, 'ties': differences.count(0),
        'weighted_gain': wins - penalty * losses,
        'p_value': _binomial_upper(discordant, wins, penalty / (1 + penalty)) if discordant else 1.0,
        'regression': {
            'numerator': losses, 'denominator': incumbent_successes,
            'value': losses / incumbent_successes if incumbent_successes else None,
            'denominator_definition': 'tasks solved by the incumbent', 'missing_count': 0,
            'status': 'ok' if incumbent_successes else 'not_applicable',
            'reason': '' if incumbent_successes else 'No tasks solved by the incumbent',
        },
    }


class Sage:
    """SAGE equations 7, 10 and 11 on one fixed paired ledger."""

    name = 'sage-paired-decision'

    def __init__(self, *, alpha=0.05, penalty=1.0, regression_cap=0.1):
        if (not _unit(alpha) or not _unit(regression_cap, closed=True) or
                type(penalty) not in (int, float) or not isfinite(penalty) or not 1 <= penalty <= 1e6):
            raise ValueError('Invalid SAGE significance, penalty or regression cap')
        self.alpha, self.penalty, self.regression_cap = alpha, penalty, regression_cap

    def decide(self, review):
        used = len(review.pairs)
        if not used or any(pair.incumbent is None or pair.candidate is None for pair in review.pairs):
            return _decision(self.name, review, 'abstain', None, self.alpha, used, 'missing_binary_evidence', {})
        stats = sage_statistics((pair.candidate - pair.incumbent for pair in review.pairs),
                                sum(pair.incumbent for pair in review.pairs), self.penalty)
        p = stats.pop('p_value')
        # The decision uses paper Eq. 7's internal 0 convention; the exported
        # measured regression ratio stays null when no task was solved.
        regression = stats['regression']['value'] or 0
        accepted = stats['weighted_gain'] > 0 and p < self.alpha and regression <= self.regression_cap
        return _decision(self.name, review, 'accept' if accepted else 'abstain', p, self.alpha, used,
                         'tests_passed' if accepted else 'gain_significance_or_regression_cap_failed',
                         stats)
