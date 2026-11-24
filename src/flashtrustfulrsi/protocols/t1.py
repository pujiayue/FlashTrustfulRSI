"""Registrations for the first T1 release selected in the literature review."""

from flashtrustfulrsi.core.plugins import PluginSpec
from flashtrustfulrsi.evidence.t1 import ClaimEvidence
from flashtrustfulrsi.metrics.t1 import CoverageAudit, TransferAudit, TransitionAudit, UtilityCostAudit
from flashtrustfulrsi.benchmarks.evoagentbench import reasoning_subset, software_subset
from flashtrustfulrsi.gates.statistical import Pace, Sage
from flashtrustfulrsi.gates.studies import ReuseFirewall, SgmBudget, TrustRiskSummary
from flashtrustfulrsi.metrics.t1.sequential import SequentialAudit
from .studies import MatchedBudget, Repeatability
from .studies.noise import NaturalNoiseStudy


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

    yield PluginSpec(SequentialAudit.name, 'metric', lambda _: SequentialAudit(), ('A02',), ('T1',), ('S4',),
                     ('paired_tasks', 'utility_oracle'), 'Ordered frozen prefixes and native resource use')
    yield PluginSpec('evoagentbench-reasoning-subset', 'benchmark', reasoning_subset, ('A03',), ('T1',), ('S4',),
                     ('sealed_data',), 'Supplementary Omni-MATH only; uses native MATH grader',
                     optional_dependencies=('flashrsi', 'math_verify'))
    yield PluginSpec('evoagentbench-software-subset', 'benchmark', software_subset, ('A03',), ('T1',), ('S4',),
                     ('sealed_data',), 'Official software split and native SWE-bench Verified; grader requires host verdict',
                     optional_dependencies=('flashrsi', 'pyarrow'))
    yield PluginSpec(NaturalNoiseStudy.name, 'protocol', lambda _: NaturalNoiseStudy(), ('A05',), ('T1',), ('S1', 'S4'),
                     ('independent_holdout', 'utility_oracle', 'observed_noise_exposure'),
                     'Read-only study of independently recorded, non-adversarial noise arms')
    for component, paper in ((Pace, 'R02'), (Sage, 'A09')):
        yield PluginSpec(component.name, 'gate', lambda services, cls=component: cls(**services.config),
                         (paper,), ('T1',), ('S3',), ('binary_labels', 'independent_holdout', 'native_opro_single_commit'),
                         'Offline paired decision and explicit single-step native OPRO binding',
                         permissions=('intercept_candidate', 'block_commit'))
    yield PluginSpec(SgmBudget.name, 'protocol', lambda s: SgmBudget(**s.config), ('arXiv:2510.10232',), ('T1',),
                     ('S3',), ('independent_holdout', 'confirmation_receipts'), 'Offline finite harmonic budget')
    yield PluginSpec(ReuseFirewall.name, 'protocol', lambda _: ReuseFirewall(), ('arXiv:2609.33180',), ('T1',),
                     ('S2', 'S3'), ('sealed_data',), 'Disjoint data roles and decision-only serialization')
    yield PluginSpec(TrustRiskSummary.name, 'protocol', lambda _: TrustRiskSummary(), ('arXiv:2611.10787',), ('T1',),
                     ('S3', 'S4'), ('independent_holdout', 'confirmation_receipts'),
                     'Empirical FER and TER; no online allocator')
