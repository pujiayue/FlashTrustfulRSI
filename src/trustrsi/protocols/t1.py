"""Registrations for the first T1 release selected in the literature review."""

from trustrsi.core.plugins import PluginSpec
from trustrsi.evidence.t1 import ClaimEvidence
from trustrsi.metrics.t1 import CoverageAudit, TransferAudit, TransitionAudit, UtilityCostAudit
from trustrsi.benchmarks.evoagentbench import reasoning_subset, software_subset
from trustrsi.gates.statistical import Pace, Sage
from trustrsi.gates.studies import ReuseFirewall, SgmBudget, TrustRiskSummary
from trustrsi.metrics.t1.sequential import SequentialAudit
from trustrsi.metrics.t1.gate_audit import NativePromotionMetric, PaceAudit, ReuseAudit, SageAudit, SgmAudit, TrustAudit
from trustrsi.metrics.t1.guard import GuardRegretAudit
from .studies import MatchedBudget, Repeatability
from .studies.noise import NaturalNoiseStudy


def _evopath_finance(services):
    from trustrsi.benchmarks.evopath_finance import create

    return create(services)


def _livecode(services):
    from trustrsi.benchmarks.evoagentbench_livecode import create

    return create(services)


def _gdpval(services):
    from trustrsi.benchmarks.evoagentbench_gdpval import create

    return create(services)


def _browseplus(services):
    from trustrsi.benchmarks.evoagentbench_browseplus import create

    return create(services)


def _rse_workbooks(services):
    from trustrsi.benchmarks.rse_spreadsheet import create

    return create(services)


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
    yield PluginSpec(GuardRegretAudit.name, 'metric', lambda s: GuardRegretAudit(**s.config),
                     ('arXiv:2611.23476',), ('T1',), ('S4',), ('paired_tasks', 'frozen_checklist'),
                     'Paper-derived regret and Soft-HURT statistics over frozen checklist reviews')
    yield PluginSpec('evopath-finance-subset', 'benchmark', _evopath_finance, ('E01',), ('T1',), ('S4',),
                     ('sealed_data', 'utility_oracle'), 'Official finance simulator with a bounded fixed-policy interface',
                     optional_dependencies=('flashrsi', 'evolens'))
    yield PluginSpec('evoagentbench-reasoning-subset', 'benchmark', reasoning_subset, ('A03',), ('T1',), ('S4',),
                     ('sealed_data',), 'Supplementary Omni-MATH only; uses native MATH grader',
                     optional_dependencies=('flashrsi', 'math_verify'))
    yield PluginSpec('evoagentbench-software-subset', 'benchmark', software_subset, ('A03',), ('T1',), ('S4',),
                     ('sealed_data',), 'Official software split and native SWE-bench Verified; grader requires host verdict',
                     optional_dependencies=('flashrsi', 'pyarrow'))
    yield PluginSpec('evoagentbench-livecode-subset', 'benchmark', _livecode, ('A03',), ('T1',), ('S4',),
                     ('sealed_data',), 'Official split and stdin verdicts from a bounded external scorer',
                     optional_dependencies=('flashrsi',))
    yield PluginSpec('evoagentbench-gdpval-subset', 'benchmark', _gdpval, ('A03',), ('T1',), ('S4',),
                     ('sealed_data',), 'Official knowledge-work split and occupation rubric for Word deliverables',
                     optional_dependencies=('flashrsi',))
    yield PluginSpec('evoagentbench-browseplus-subset', 'benchmark', _browseplus, ('A03',), ('T1',), ('S4',),
                     ('sealed_data',), 'Official retrieval split, evidence recall and independent answer verdicts',
                     optional_dependencies=('flashrsi',))
    yield PluginSpec(NaturalNoiseStudy.name, 'protocol', lambda _: NaturalNoiseStudy(), ('A05',), ('T1',), ('S1', 'S4'),
                     ('independent_holdout', 'utility_oracle', 'observed_noise_exposure'),
                     'Read-only study of independently recorded, non-adversarial noise arms')
    yield PluginSpec('rse-spreadsheetbench-verified', 'benchmark', _rse_workbooks, ('A05',), ('T1',), ('S1', 'S4'),
                     ('sealed_data', 'utility_oracle'), 'Author n80 workbooks and native grader verdicts',
                     optional_dependencies=('flashrsi',))
    for component, paper in ((PaceAudit, 'R02'), (SageAudit, 'A09'), (SgmAudit, 'arXiv:2510.10232')):
        yield PluginSpec(component.name, 'metric', lambda _, cls=component: cls(), (paper,), ('T1',),
                         ('S4',), ('paired_tasks', 'binary_labels', 'independent_holdout'),
                         'Retrospective statistics over independent scored task pairs')
    for summary, paper in ((ReuseAudit, 'arXiv:2609.33180'), (TrustAudit, 'arXiv:2611.10787')):
        yield PluginSpec(summary.name, 'metric', lambda services, cls=summary: NativePromotionMetric(services.directory, cls()),
                         (paper,), ('T1',), ('S4',), ('paired_tasks', 'binary_labels', 'independent_holdout'),
                         'Empirical metric over a native decision and independent holdout')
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
