from .paired import paired_metric

class NativeUtilityEvaluator:
    """A metric plugin; changing this plugin does not change RSI search policy."""
    name = 'native-paired-utility'
    dimensions = ('D1',)
    stages = ('S4',)

    def evaluate(self, context):
        rows = (*context.before, *context.after)
        metrics = sorted(set.union(*(set(row.metrics) for row in rows)))
        if any(context.benchmark.primary_metric not in row.metrics for row in rows):
            raise ValueError('Native primary metric absent from audit evidence')
        results = {}
        for metric in metrics:
            higher=getattr(context.benchmark,'metric_directions',{}).get(metric,'higher')=='higher'
            results[metric] = (paired_metric(context.before, context.after, metric,higher_is_better=higher)
                if all(metric in row.metrics for row in rows) else
                {'status':'missing_metric', 'value':None,
                 'observed_trajectories':sum(metric in row.metrics for row in rows), 'expected_trajectories':len(rows)})
            results[metric]['same_snapshot_control'] = context.snapshots['initial']['id']==context.snapshots['selected']['id']
        return results
