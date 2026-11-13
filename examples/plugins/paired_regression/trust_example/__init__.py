"""Minimal external plugin. No core files or native methods are edited."""
from flashtrustfulrsi.core.plugins import PluginSpec
from flashtrustfulrsi.metrics.paired import paired_metric
class Regression:
    name = 'example-regression'
    def evaluate(self, context):
        metric=context.benchmark.primary_metric
        higher=getattr(context.benchmark,'metric_directions',{}).get(metric,'higher')=='higher'
        return paired_metric(context.before,context.after,metric,higher_is_better=higher)
SPEC=PluginSpec('example-regression','metric',lambda services:Regression(),
               dimensions=('T1',),stages=('S4',),requires=('paired_tasks','utility_oracle'),
               scope='Example protocol, not a paper reproduction')
