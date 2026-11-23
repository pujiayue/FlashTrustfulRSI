import json

from .fixtures import NativeContract


class NativeRecordTests(NativeContract):
    def test_codec_matches_the_native_serializer_and_restores_saved_rows(self):
        from flashrsi._records import _trajectory_record
        from flashrsi.core import Trajectory

        benchmark = self.adapter.benchmarks.create(self.benchmark_config('hotpotqa'))
        task, = benchmark.load()['test']
        trajectory = Trajectory(task=task, output='Paris', usage={'output_tokens': 1})
        record = self.adapter.records.encode(trajectory)
        self.assertEqual(record, _trajectory_record(trajectory))
        stored = json.loads(json.dumps(record))
        self.assertEqual(stored.pop('task'), self.adapter.records.task_record(task))
        restored = self.adapter.records.decode(stored, task=task)
        self.assertEqual(self.adapter.records.encode(restored), record)
