from ..common import paired_metric
from ..binary import counts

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
