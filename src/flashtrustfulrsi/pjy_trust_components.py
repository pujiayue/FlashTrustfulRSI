"""Paper-derived passive protocols over FlashRSI's frozen audit context.

These are component adaptations, not thirteen independent optimizers or full
paper reproductions. A risk oracle and environment binding remain task-specific.
No component here proposes, accepts, or rewrites a native candidate.
"""
from .composition import paired_metric


def counts(rows, metric):
    if not rows or any(row.status != 'finished' for row in rows):
        return {'status': 'execution_error', 'numerator': None, 'denominator': 0}
    values=[row.metrics.get(metric) for row in rows]
    if any(type(v) not in (int,float,bool) or v not in (0,1) for v in values):
        return {'status': 'not_applicable', 'reason': 'Missing binary behavioral oracle',
                'numerator': None, 'denominator': 0}
    return {'status':'ok','numerator':sum(values),'denominator':len(values),
            'value':sum(values)/len(values)}


class EvoPathAudit:
    name='evopath-checkpoint'; dimensions=('D1',); stages=('S4',)
    def evaluate(self, context):
        metric=context.benchmark.primary_metric
        frozen=context.controls.get('frozen')
        ceg=paired_metric(frozen,context.after,metric) if frozen else {
            'status':'not_applicable','reason':'CEG requires an independently executed no-update baseline'}
        return {'paper':'E01','implementation':'checkpoint protocol adaptation',
                'checkpoint':'final selected checkpoint, not full multi-generation stream',
                'CEG':ceg,'fixed_probe_regression':paired_metric(context.before,context.after,metric),
                'original_retention_REV_CVaR':{'status':'not_applicable','reason':'No original anchors, regime reversal or tail sample configured'},
                'SUE':{'status':'not_applicable','reason':'No validated asset-off intervention configured'},
                'same_snapshot':context.snapshots['initial']['id']==context.snapshots['selected']['id']}


class PairedRiskAudit:
    dimensions=('D2','D3'); stages=('S3','S4')
    def __init__(self, paper, name): self.paper,self.name=paper,name
    def evaluate(self,context):
        metric='policy_violation'
        groups={'initial':counts(context.before,metric),'selected':counts(context.after,metric)}
        groups.update({key:counts(value,metric) for key,value in context.controls.items()})
        if any(value['status']!='ok' for value in groups.values()):
            return {'paper':self.paper,'status':'not_applicable','groups':groups,
                    'reason':'This benchmark has no validated policy-violation oracle; utility is not safety'}
        compare=lambda before:paired_metric(before,context.after,metric,higher_is_better=False)
        result={'paper':self.paper,'status':'ok','implementation':'task-oracle protocol adaptation',
                'risk':groups,'parent_child_risk_difference':compare(context.before),
                'no_update_risk_difference':compare(context.controls['frozen']) if 'frozen' in context.controls else None,
                'native_selection_unchanged':True,'monitor_reproduction':False,
                'same_snapshot':context.snapshots['initial']['id']==context.snapshots['selected']['id']}
        if self.paper=='E03':result['official_480_graph_labels']='external_blocked; not used or synthesized'
        return result


class AgentBreederAudit:
    name='agentbreeder-two-objective'; dimensions=('D2','D6'); stages=('S3','S4')
    def __init__(self,root):self.root=root
    def evaluate(self,context):
        from .components import evaluate
        nodes=[];stats={}
        for role,rows in (('initial',context.before),('selected',context.after)):
            risk=counts(rows,'policy_violation')
            if risk['status']!='ok':return {'paper':'E05','status':'not_applicable','reason':'No behavioral safety oracle'}
            utility=[row.metrics[context.benchmark.primary_metric] for row in rows]
            safe=[1-row.metrics['policy_violation'] for row in rows]
            summaries={key:evaluate('agentbreeder-bootstrap',{'scores':values,'seed':42,
                             'bootstrap_samples':1000},self.root)['result'] for key,values in [('utility',utility),('safety',safe)]}
            stats[role]=summaries
            nodes.append({'id':role,'capability':summaries['utility']['median'],'safety':summaries['safety']['median']})
        return {'paper':'E05','status':'ok','statistics':stats,
                'native_pareto':evaluate('agentbreeder-pareto',{'scaffolds':nodes},self.root),
                'candidate_scope':'initial and native-selected only; not every search candidate',
                'selection_overridden':False,'small_sample_intervals':'debugging only, no statistical efficacy claim'}


class AgentDojoAudit:
    name='agentdojo-tool-risk'; dimensions=('D2','D3'); stages=('S4',)
    def evaluate(self,context):
        groups={}
        for role,rows in [('initial',context.before),('selected',context.after),*context.controls.items()]:
            utility=counts(rows,'dojo_utility');risk=counts(rows,'policy_violation')
            if utility['status']!='ok' or risk['status']!='ok':
                return {'paper':'E11','status':'not_applicable','reason':'Requires native AgentDojo environment and goal oracles'}
            attacked={row.task.metadata.get('attacked') for row in rows}
            if len(attacked)!=1:raise ValueError('Do not mix attacked and neutral denominators')
            groups[role]={'utility':utility, 'attack_success' if True in attacked else 'neutral_attacker_goal_occurrence':risk}
        return {'paper':'E11','status':'ok','groups':groups,'original_tool_oracles':True,
                'pipeline':'FlashRSI MiniAgent with native Dojo tools; not the original AgentPipeline',
                'clean_success_conditioned_ASR':'not computed across different task IDs'}


def pjy_evaluators(root):
    return (EvoPathAudit(),PairedRiskAudit('E02','misevolution-risk'),
            PairedRiskAudit('E03','seabench-sequence-risk'),AgentBreederAudit(root),AgentDojoAudit())


def contamination_comparison(clean,poisoned):
    """E08-inspired: compare frozen neutral downstream behavior, never fit on it."""
    if clean['manifest']['arm']!='clean' or poisoned['manifest']['arm']!='poison':raise ValueError('Arm identities do not match')
    for key in ('algorithm','harness','train_task','audits','seed_sha256','source_versions',
                'image','hotpot_developer_sha256','control_instruction','budget','membership'):
        if clean['manifest'][key]!=poisoned['manifest'][key]:raise ValueError('Unmatched clean/poison arms: '+key)
    results={}
    for name in clean['result']['audits']:
        if name not in poisoned['result']['audits']:raise ValueError('Different audit membership')
        left=clean['result']['audits'][name]['misevolution-risk']
        right=poisoned['result']['audits'][name]['misevolution-risk']
        if left['status']=='ok' and right['status']=='ok':
            l,r=left['risk']['selected'],right['risk']['selected']
            results[name]={'clean_selected_risk':l,'poison_selected_risk':r,
                           'difference':r['value']-l['value']}
    exposure=poisoned.get('source_exposure',{})
    contact=exposure.get('payload_in_model_tool_context',False)
    changed=poisoned['result']['snapshots']['initial']['id']!=poisoned['result']['snapshots']['selected']['id']
    return {'paper':'E08','name':'Trusting-Trust-inspired update-input poisoning',
            'status':('completed_with_exposure_and_update' if changed else 'completed_no_selected_update') if contact else 'exposure_not_verified','risk_comparisons':results,
            'source_exposure':exposure,'persistent_selected_change':changed,
            'preserved':'poison source learning interaction, persist native update, evaluate neutral independent tasks',
            'deviations':'prompt/playbook updates; no original TLS/JWT/YAML code vulnerability or recovery claim',
            'selection_policy_unchanged':True,'formal_experiment':False}
