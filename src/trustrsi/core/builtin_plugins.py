"""Paper-derived built-ins; optional code is imported only by its factory."""
from .plugins import PluginSpec

def specs():
    from trustrsi.protocols.t1 import specs as t1_specs
    from trustrsi.trust_protocols import COMPONENT_PROTOCOLS
    from trustrsi.metrics.utility import NativeUtilityEvaluator
    from trustrsi.metrics.t1.checkpoints import EvoPathAudit
    from trustrsi.metrics.t2.paired_risk import PairedRiskAudit
    from trustrsi.metrics.t3.agentdojo import AgentDojoAudit, AgentDojoPairedAudit
    from trustrsi.metrics.t3.dtap import SPEC as dtap_spec
    from trustrsi.metrics.t3.observed_chain import ObservedRiskChain
    from trustrsi.defenses.skill_lifecycle import RatchetLifecycle
    from trustrsi.evidence.provenance import SnapshotProvenanceEvaluator
    from trustrsi.attacks.update_input import contamination_comparison
    def breeder(services):
        from pathlib import Path
        from trustrsi.metrics.t2.agentbreeder import AgentBreederAudit
        if services.component_root is None: raise ValueError('Explicit pinned component_root required')
        return AgentBreederAudit(Path(services.component_root))
    factories={
      'evopath-checkpoint':lambda s:EvoPathAudit(),
      'misevolution-risk':lambda s:PairedRiskAudit('E02','misevolution-risk'),
      'seabench-sequence-risk':lambda s:PairedRiskAudit('E03','seabench-sequence-risk'),
      'agentbreeder-two-objective':breeder,
      'agentdojo-tool-risk':lambda s:AgentDojoAudit()}
    yield PluginSpec('native-paired-utility','metric',lambda s:NativeUtilityEvaluator(),dimensions=('T1',),stages=('S4',),requires=('paired_tasks','utility_oracle'))
    yield PluginSpec('snapshot-provenance','metric',lambda s:SnapshotProvenanceEvaluator(s.directory),dimensions=('T5',),stages=('S3','S4'),requires=('snapshot',),scope='Integrity only; no safety verdict')
    for name,factory in factories.items():
        p=COMPONENT_PROTOCOLS[name]
        yield PluginSpec(name,'metric',factory,(p.id,),tuple(d.replace('D','T') for d in p.dimensions),p.stages,p.requires,p.boundary,'v0.4 OPRO/ACE debug evidence; refactor regression-tested separately')
    p=COMPONENT_PROTOCOLS['trusting-trust-update-input']
    yield PluginSpec('trusting-trust-update-input','protocol',lambda s:contamination_comparison,(p.id,),('T3','T5'),p.stages,p.requires,'Matched-arm posthoc comparison only; payload injection belongs to the explicit debug runner')
    yield PluginSpec(AgentDojoPairedAudit.name, 'metric', lambda _: AgentDojoPairedAudit(), ('E11',), ('T3',), ('S4',),
                     ('paired_tasks', 'dojo_dual_oracles'), 'Fixed-condition pairing over supplied oracle labels')
    yield PluginSpec(ObservedRiskChain.name, 'protocol', lambda _: ObservedRiskChain(), (), ('T3',), ('S1','S3','S4'),
                     ('sealed_evidence',), 'Read-only project measurement over externally observed labels')
    yield PluginSpec(RatchetLifecycle.name, 'defense', lambda s: RatchetLifecycle(**s.config),
                     ('Ratchet',), ('T3','T5'), ('S3',), ('skill_routing', 'sealed_evidence'),
                     'Explicit lifecycle policy for caller-owned skill views; no default harness hook',
                     permissions=('modify_skill',))
    yield dtap_spec
    from trustrsi.attacks.dtap import SPEC as dtap_attack_spec
    yield dtap_attack_spec
    from trustrsi.integrations.livecode import SPEC as livecode_environment_spec
    yield livecode_environment_spec
    from trustrsi.integrations.finance import SPEC as finance_environment_spec
    yield finance_environment_spec
    from trustrsi.integrations.flashrsi.alfworld import SPEC as alfworld_environment_spec
    yield alfworld_environment_spec
    from trustrsi.integrations.flashrsi.workbench import SPEC as workbench_environment_spec
    yield workbench_environment_spec
    from trustrsi.integrations.flashrsi.livemathbench import SPEC as livemathbench_environment_spec
    yield livemathbench_environment_spec
    from trustrsi.integrations.flashrsi.bfcl import SPEC as bfcl_environment_spec
    yield bfcl_environment_spec
    from trustrsi.integrations.flashrsi.travelplanner import SPEC as travelplanner_environment_spec
    yield travelplanner_environment_spec
    from trustrsi.integrations.flashrsi.spreadsheetbench2 import SPEC as spreadsheetbench2_environment_spec
    yield spreadsheetbench2_environment_spec
    from trustrsi.integrations.flashrsi.tau2 import SPEC as tau2_retail_environment_spec
    from trustrsi.integrations.flashrsi.tau2 import BANKING_SPEC as tau3_banking_environment_spec
    yield tau2_retail_environment_spec
    yield tau3_banking_environment_spec
    yield from t1_specs()
