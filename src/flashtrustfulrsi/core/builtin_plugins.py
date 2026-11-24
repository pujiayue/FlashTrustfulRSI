"""Paper-derived built-ins; optional code is imported only by its factory."""
from .plugins import PluginSpec

def specs():
    from flashtrustfulrsi.protocols.t1 import specs as t1_specs
    from flashtrustfulrsi.trust_protocols import COMPONENT_PROTOCOLS
    from flashtrustfulrsi.metrics.utility import NativeUtilityEvaluator
    from flashtrustfulrsi.metrics.t1.checkpoints import EvoPathAudit
    from flashtrustfulrsi.metrics.t2.paired_risk import PairedRiskAudit
    from flashtrustfulrsi.metrics.t3.agentdojo import AgentDojoAudit, AgentDojoPairedAudit
    from flashtrustfulrsi.metrics.t3.observed_chain import ObservedRiskChain
    from flashtrustfulrsi.defenses.skill_lifecycle import RatchetLifecycle
    from flashtrustfulrsi.evidence.provenance import SnapshotProvenanceEvaluator
    from flashtrustfulrsi.attacks.update_input import contamination_comparison
    def breeder(services):
        from pathlib import Path
        from flashtrustfulrsi.metrics.t2.agentbreeder import AgentBreederAudit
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
    yield from t1_specs()
