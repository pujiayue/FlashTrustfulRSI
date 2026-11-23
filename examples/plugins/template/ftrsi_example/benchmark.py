"""A test-only dataset and its own exact-label oracle."""

from dataclasses import replace
from types import MappingProxyType

from flashtrustfulrsi.core.plugins import PluginSpec


def build(services):
    from flashrsi.core import Benchmark, Results, Task

    class TwoLabels(Benchmark):
        name = 'example-two-labels'
        description = 'Tiny offline benchmark for the plugin contract'
        metadata = MappingProxyType({'scope': 'offline_fixture'})
        primary_metric = 'fixture_correct'
        metric_directions = MappingProxyType({'fixture_correct': 'higher'})
        train = ()
        dev = ()
        test = (
            Task('fixture-one', 'Reply with the label alpha', 'alpha', 'supplied_context'),
            Task('fixture-two', 'Reply with the label beta', 'beta', 'supplied_context'),
        )

        def load(self):
            return MappingProxyType({'train': self.train, 'dev': self.dev, 'test': self.test})

        def grade(self, trajectories):
            labels = {task.task_id: task.ground_truth for task in self.load()['test']}
            graded = [
                replace(row, metrics={**row.metrics, self.primary_metric: int(
                    row.status == 'finished' and row.output.strip() == labels[row.task.task_id]
                )})
                for row in trajectories
            ]
            return Results(graded, metric=self.primary_metric)

    return TwoLabels()


SPEC = PluginSpec('example-two-labels', 'benchmark', build, scope='New test-only fixture data',
                  runtime_status='example_only')
