from .paired import paired_metric
from .binary import counts

class AgentBreederAudit:
    name='agentbreeder-two-objective'; dimensions=('D2','D6'); stages=('S3','S4')
    def __init__(self,root):self.root=root
    def evaluate(self,context):
        from flashtrustfulrsi.components import evaluate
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
