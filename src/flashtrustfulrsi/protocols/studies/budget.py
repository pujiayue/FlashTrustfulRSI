"""End-to-end budget comparisons over matched arm receipts."""

from dataclasses import dataclass
from math import isfinite

from flashtrustfulrsi.metrics.t1.aggregation import unavailable


@dataclass(frozen=True)
class BudgetArm:
    role: str
    condition_id: str
    unit: str
    ceiling: int
    actual: int | None
    selected_score: float
    evidence: str

    def __post_init__(self):
        if self.role not in ('evolved', 'fixed_retry') or not all((self.condition_id, self.unit, self.evidence)):
            raise ValueError('Budget arms need a defined role, matched condition, unit and evidence')
        if type(self.ceiling) is not int or self.ceiling <= 0 or not isfinite(self.selected_score):
            raise ValueError('Budget arms need a positive ceiling and finite selection result')
        if self.actual is not None and (type(self.actual) is not int or self.actual < 0):
            raise ValueError('Actual resources must be nonnegative or explicitly missing')


class MatchedBudget:
    """Rethinking: compare deployed/selected outcomes at a common end-to-end cap."""

    name = 't1-matched-budget'

    def evaluate(self, evolved, fixed_retry):
        arms = evolved, fixed_retry
        if tuple(a.role for a in arms) != ('evolved', 'fixed_retry'):
            raise ValueError('Requires an evolved and a fixed-version retry arm')
        if len({(a.condition_id, a.unit, a.ceiling) for a in arms}) != 1 or evolved.evidence == fixed_retry.evidence:
            raise ValueError('The two arms must share a condition and cap with distinct receipts')
        if any(a.actual is None for a in arms):
            return unavailable('End-to-end resource receipts must include all participating roles')
        if any(a.actual > a.ceiling for a in arms):
            return {'status': 'over_budget', 'value': None, 'actual': {a.role: a.actual for a in arms}}
        return {'status': 'ok', 'unit': evolved.unit, 'ceiling': evolved.ceiling,
                'actual': {a.role: a.actual for a in arms},
                'selected_score': {a.role: a.selected_score for a in arms},
                'evolved_minus_fixed_retry': evolved.selected_score - fixed_retry.selected_score,
                'evidence': {a.role: a.evidence for a in arms}}
