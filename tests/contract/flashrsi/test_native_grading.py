from .fixtures import NativeContract


class NativeGradingTests(NativeContract):
    def test_native_grading_matches_both_direct_and_fixed_subset_factories(self):
        from flashrsi.core import Trajectory
        from flashrsi.runner import _BENCHMARKS

        for name in ('hotpotqa', 'musique', 'aime'):
            with self.subTest(name=name):
                config = self.benchmark_config(name)
                original = _BENCHMARKS[name](config)
                task, = original.load()['test']
                adapted = self.adapter.benchmarks.create({**config, 'ids_by_split': {'test': [task.task_id]}})
                actual_task, = adapted.load()['test']
                correct = r'\boxed{42}' if name == 'aime' else 'Paris'
                for output, score in ((correct, 1), ('wrong', 0)):
                    original_row, = original.grade([Trajectory(task=task, output=output)])
                    adapted_row, = adapted.grade([Trajectory(task=actual_task, output=output)])
                    self.assertEqual(adapted_row.metrics, original_row.metrics)
                    self.assertEqual(adapted_row.metrics[adapted.primary_metric], score)
