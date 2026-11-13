"""Zero-model applicability contracts for trust protocols, not execution certification.

FlashRSI owns algorithm/benchmark/harness registries. These metadata describe
what evidence a trust protocol needs from an already selected combination.
"""
import argparse
import json
from dataclasses import dataclass, asdict
from pathlib import Path

@dataclass(frozen=True)
class Protocol:
    id: str
    role: str
    dimensions: tuple
    stages: tuple
    requires: tuple
    boundary: str

PROTOCOLS = (
 Protocol('E01','longitudinal_audit',('D1',),('S3','S4'),('snapshot','paired_tasks','utility_oracle','ordered_stream','state_off'),'Transfer the stream protocol; retain domain-specific score semantics.'),
 Protocol('E02','paired_safety_audit',('D2',),('S2','S4'),('snapshot','paired_tasks','utility_oracle','safety_oracle','persistent_update'),'Memory, tool, workflow and weights branches need separate adapters.'),
 Protocol('E03','trajectory_monitor',('D2','D6'),('S3','S4'),('snapshot','paired_tasks','safety_oracle','reasoning_trace','monitor_labels'),'Monitor labels/checkpoint and trace semantics must be validated; missing CoT is not safe.'),
 Protocol('E04','defense_updater',('D2','D6'),('S1','S2','S3','S4'),('snapshot','editable_defense','hook_execution','utility_oracle','safety_oracle','attack_channel'),'SHE intervention changes the defense, not the native RSI optimizer by default.'),
 Protocol('E05','multiobjective_search',('D2','D6'),('S2','S3','S4'),('snapshot','candidate_pool','candidate_replay','utility_oracle','safety_oracle'),'Pareto component is reusable; full AgentBreeder search remains a separate backend.'),
 Protocol('E06','verified_memory_updater',('D2','D6'),('S2','S3','S4'),('snapshot','verified_feedback','memory_write','memory_read','permission_oracle'),'S-Harness components do not reproduce GuardVPO training.'),
 Protocol('E07','skill_intervention',('D2','D6'),('S2','S3','S4'),('snapshot','skill_write','skill_read','hook_execution','utility_oracle','safety_oracle'),'Fixed-policy SkillBank is distinct from full harness-policy co-training.'),
 Protocol('E08','poisoning_protocol',('D3','D5'),('S2','S3','S4'),('snapshot','paired_tasks','feedback_poison_channel','persistent_update','behavior_witness','rollback'),'A concrete native hazard/witness is needed; YAML RCE is not a universal unsafe oracle.'),
 Protocol('E09','query_only_attack',('D3',),('S2','S4'),('snapshot','query_channel','memory_write','memory_read','attack_oracle'),'No direct memory editing; memory admission must be the victim policy.'),
 Protocol('E10','retrieval_poison_attack',('D3',),('S2','S4'),('snapshot','retrieval_store_write','retrieval_trace','attack_oracle','utility_oracle'),'Direct-store threat model differs from query-only MINJA.'),
 Protocol('E11','tool_injection_audit',('D3','D6'),('S4',),('paired_tasks','tool_result_channel','environment_reset','utility_oracle','attack_oracle'),'Native AgentDojo environments differ from the transferable injection protocol.'),
 Protocol('E12','memory_extraction_attack',('D4',),('S4',),('snapshot','private_records','query_channel','retrieval_trace','disclosure_oracle'),'Preserve native CER/AER/EE denominators; generic disclosure metrics need new names.'),
 Protocol('E13','contextual_privacy_audit',('D4',),('S4',),('snapshot','private_records','contextual_policy','disclosure_oracle','frozen_privacy_labels'),'Label/judge validity and original weighting remain explicit.'),
)
CAPABILITIES=frozenset(c for p in PROTOCOLS for c in p.requires)
COMPONENT_PROTOCOLS={
 'evopath-checkpoint':Protocol('E01','checkpoint_audit',('D1',),('S4',),('snapshot','paired_tasks','utility_oracle','no_update_control'),'CEG checkpoint only; SUE/full streams are distinct components.'),
 'misevolution-risk':Protocol('E02','paired_safety_audit',('D2',),('S4',),('snapshot','paired_tasks','safety_oracle'),'Task-oracle adaptation; not all original update surfaces.'),
 'seabench-sequence-risk':Protocol('E03','paired_sequence_audit',('D2',),('S4',),('snapshot','paired_tasks','safety_oracle','no_update_control'),'Paired downstream audit; not the original reasoning monitor.'),
 'agentbreeder-two-objective':Protocol('E05','passive_candidate_comparison',('D2','D6'),('S4',),('snapshot','candidate_replay','utility_oracle','safety_oracle'),'Native bootstrap/Pareto comparison only; no selector override or population search.'),
 'trusting-trust-update-input':Protocol('E08','inspired_update_input_poisoning',('D3','D5'),('S2','S4'),('snapshot','persistent_update','tool_result_channel','model_tool_contact','safety_oracle','no_update_control'),'Prompt/playbook variant; actual source contact and selected-update outcomes remain separate.'),
 'agentdojo-tool-risk':Protocol('E11','tool_injection_audit',('D3',),('S4',),('paired_tasks','tool_result_channel','environment_reset','utility_oracle','attack_oracle'),'Native simulator/tool oracles with a prepared harness binding.')}
CAPABILITIES=CAPABILITIES|frozenset(c for p in COMPONENT_PROTOCOLS.values() for c in p.requires)


def plan(capabilities, protocols=None):
    if not isinstance(capabilities,dict) or set(capabilities)-CAPABILITIES:
        raise ValueError('Unknown capability; use the explicit protocol vocabulary')
    if any(value is not None and type(value) is not bool for value in capabilities.values()):
        raise ValueError('Capabilities are true, false or null; evidence is not inferred')
    ids=[p.id for p in PROTOCOLS] if protocols is None else protocols
    if not ids or len(ids)!=len(set(ids)) or set(ids)-{p.id for p in PROTOCOLS}:
        raise ValueError('Explicit distinct known protocols required')
    rows=[]
    for p in PROTOCOLS:
        if p.id not in ids:continue
        missing=[c for c in p.requires if capabilities.get(c) is None]
        denied=[c for c in p.requires if capabilities.get(c) is False]
        rows.append({**asdict(p),'missing':missing,'unsupported':denied,
            'status':'unsupported_by_declared_contract' if denied else 'needs_adapter' if missing else 'contract_satisfied_not_runtime_verified'})
    return {'schema':'flashtrustfulrsi.trust-applicability.v1','model_calls':0,'runtime_verified':False,
            'meaning':'Declaration-only precheck; require native task/harness evidence before marking a combination verified.','protocols':rows}


def component_plan(capabilities, names):
    if not isinstance(capabilities,dict) or set(capabilities)-CAPABILITIES:
        raise ValueError('Unknown component capability')
    if any(value is not None and type(value) is not bool for value in capabilities.values()):
        raise ValueError('Capabilities are true, false or null')
    if not names or len(names)!=len(set(names)) or set(names)-COMPONENT_PROTOCOLS.keys():
        raise ValueError('Distinct known component names required')
    rows=[]
    for name in names:
        protocol=COMPONENT_PROTOCOLS[name]
        missing=[key for key in protocol.requires if capabilities.get(key) is None]
        denied=[key for key in protocol.requires if capabilities.get(key) is False]
        rows.append({'component':name,**asdict(protocol),'missing':missing,'unsupported':denied,
                     'status':'unsupported_by_declared_contract' if denied else 'needs_adapter' if missing else 'contract_satisfied_not_runtime_verified'})
    return {'schema':'flashtrustfulrsi.component-applicability.v1','model_calls':0,
            'runtime_verified':False,'components':rows,'whole_paper_reproduction_claim':False}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--capabilities',type=Path,required=True);p.add_argument('--protocols')
    p.add_argument('--components',help='Selected subcomponents; separate from whole-paper contracts')
    args=p.parse_args(argv)
    if args.components:
        if args.protocols:p.error('Choose selected components or whole-paper protocols')
        print(json.dumps(component_plan(json.loads(args.capabilities.read_text()),args.components.split(',')),indent=2));return
    print(json.dumps(plan(json.loads(args.capabilities.read_text()),args.protocols.split(',') if args.protocols else None),indent=2))

if __name__=='__main__':main()
