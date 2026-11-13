from .paired import paired_metric
from .binary import counts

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
