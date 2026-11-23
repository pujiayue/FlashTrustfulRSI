"""Registrations for the first T1 release selected in the literature review."""

from flashtrustfulrsi.core.plugins import PluginSpec
from flashtrustfulrsi.evidence.t1 import ClaimEvidence
from flashtrustfulrsi.metrics.t1 import CoverageAudit, TransferAudit, TransitionAudit, UtilityCostAudit
from .studies import MatchedBudget, Repeatability


def specs():
    definitions = (
        (TransitionAudit, 'metric', ('B01', 'E01'), ('paired_tasks', 'utility_oracle'),
         'Native pair, binary regression and optional checkpoint/no-update comparisons'),
        (TransferAudit, 'metric', ('A03',), ('paired_tasks', 'utility_oracle', 'independent_holdout', 'frozen_control'),
         'Source-only learning followed by heldout grading and no-update control'),
        (CoverageAudit, 'metric', ('B03', 'B02'), ('paired_tasks', 'binary_labels', 'independent_attempts'),
         'Repeated frozen attempts and observed coverage'),
        (UtilityCostAudit, 'metric', ('A02', 'B02'), ('paired_tasks', 'utility_oracle'),
         'Utility and available audit-rollout cost fields'),
        (ClaimEvidence, 'report', ('A12',), ('snapshot',),
         'Evidence report under the passive evaluator contract; no extra score'),
        (Repeatability, 'protocol', ('A01',), ('full_loop_receipts',),
         'Compare separate completed native loops with matched starting conditions'),
        (MatchedBudget, 'protocol', ('B02',), ('matched_budget_receipts',),
         'Compare end-to-end budgets and selected outcomes using separate arm receipts'),
    )
    for component, kind, papers, requirements, scope in definitions:
        yield PluginSpec(component.name, kind, lambda services, cls=component: cls(),
                         papers, ('T1',), ('S4',), requirements, scope)
