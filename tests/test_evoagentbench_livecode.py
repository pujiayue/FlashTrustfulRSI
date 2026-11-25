"""The LiveCodeBench plugin scores only complete, matching verifier receipts."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


@unittest.skipUnless(find_spec('flashrsi'), 'pinned native FlashRSI required')
class LiveCodeSubsetTest(unittest.TestCase):
    def test_role_isolation_and_verifier_denominator(self):
        from flashrsi.core import Trajectory
        from trustrsi.api import create_benchmark
        from trustrsi.benchmarks.evoagentbench_livecode import GRADER_REVISION

        with TemporaryDirectory() as folder:
            path = Path(folder) / 'test.json'
            blob = json.dumps([{'task_id': 'heldout', 'question': 'Write a program.',
                                'tests': [{'input': '', 'output': 'ok'}, {'input': '', 'output': 'OK'}]}]).encode()
            path.write_bytes(blob)
            config = {'name': 'evoagentbench-livecode-subset', 'release_root': folder,
                      'split': 'test', 'data_path': str(path), 'sha256': sha256(blob).hexdigest()}
            membership = {'domains': {'Code Implementation': {'train': ('source',), 'test': ('heldout',)}}}
            with patch('trustrsi.benchmarks.evoagentbench_livecode.released_membership', return_value=membership):
                benchmark = create_benchmark(config)
                benchmark.load()
                self.assertFalse(benchmark.train)
                self.assertFalse(benchmark.dev)
                (task,) = benchmark.test
                self.assertNotIn('tests', task.metadata)
                event = {'type': 'LiveCodeBenchVerifier', 'task_id': task.task_id,
                         'task_checksum': task.metadata['task_checksum'], 'grader_revision': GRADER_REVISION,
                         'tested': 2, 'passed': 2}
                record = Trajectory(task=task, messages=(event,))
                self.assertEqual(benchmark.grade([record])[0].metrics['success'], 1)
                partial = {**event, 'passed': 1}
                self.assertEqual(benchmark.grade([replace(record, messages=(partial,))])[0].metrics['success'], 0)
                with self.assertRaises(ValueError):
                    benchmark.grade([replace(record, messages=({**partial, 'tested': 1},))])
                with self.assertRaises(ValueError):
                    create_benchmark({**config, 'split': 'train'}).load()
