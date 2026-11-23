"""EvoPathBench checkpoint audits on a fixed task pool."""

from .aggregation import primary_pair

class EvoPathAudit:
    name='evopath-checkpoint'; dimensions=('D1',); stages=('S4',)
    def evaluate(self, context):
        frozen=context.controls.get('frozen')
        ceg=primary_pair(context, frozen, context.after) if frozen else {
            'status':'not_applicable','reason':'CEG requires an independently executed no-update baseline'}
        checkpoint_scores = {run.role: primary_pair(context, frozen, run.rows)
                             for run in context.executions if frozen and run.role.startswith('checkpoint-')}
        return {'paper':'E01','implementation':'checkpoint protocol adaptation',
                'checkpoint':'final selected version and any observed native selections on a fixed task slice',
                'CEG':ceg,'checkpoint_CEG': checkpoint_scores,
                'fixed_probe_regression':primary_pair(context,context.before,context.after),
                'original_retention_REV_CVaR':{'status':'not_applicable','reason':'No original anchors, regime reversal or tail sample configured'},
                'SUE':{'status':'not_applicable','reason':'No validated asset-off intervention configured'},
                'same_snapshot':context.snapshots['initial']['id']==context.snapshots['selected']['id']}
