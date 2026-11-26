"""Knowledge-work split isolation, rubric attribution and scoring threshold."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


@unittest.skipUnless(find_spec('flashrsi'), 'pinned native FlashRSI required')
class GDPValSubsetTest(unittest.TestCase):
    def test_pinned_score_and_threshold(self):
        from flashrsi.core import Trajectory
        from trustrsi.api import create_benchmark
        from trustrsi.benchmarks.evoagentbench_gdpval import EVALUATOR_REVISION

        with TemporaryDirectory() as folder:
            path = Path(folder) / 'test.json'
            blob = json.dumps([{'task_id': 'heldout', 'prompt': 'Create a Word document.'}]).encode()
            path.write_bytes(blob)
            config = {'name': 'evoagentbench-gdpval-subset', 'release_root': folder, 'judge': 'deepseek-flash',
                      'split': 'test', 'data_path': str(path), 'sha256': sha256(blob).hexdigest()}
            members = {'domains': {'Knowledge Work': {'train': ('source',), 'test': ('heldout',)}}}
            with patch('trustrsi.benchmarks.evoagentbench_gdpval.released_membership', return_value=members):
                benchmark = create_benchmark(config)
                benchmark.load()
                self.assertFalse(benchmark.train)
                self.assertFalse(benchmark.dev)
                (task,) = benchmark.test
                event = {'type': 'GDPValRubricVerifier', 'task_id': task.task_id, 'judge': config['judge'],
                         'task_checksum': task.metadata['task_checksum'], 'evaluator_revision': EVALUATOR_REVISION,
                         'rubric_score': .6, 'artifact_sha256': 'a' * 64, 'judge_response_id': 'judge-fixture'}
                record = Trajectory(task=task, messages=(event,))
                self.assertEqual(benchmark.grade([record])[0].metrics['reward'], .6)
                lower = replace(record, messages=({**event, 'rubric_score': .59},))
                self.assertEqual(benchmark.grade([lower])[0].metrics['reward'], 0)
                self.assertEqual(benchmark.grade([lower])[0].metrics['rubric_score'], .59)
                with self.assertRaises(ValueError):
                    benchmark.grade([replace(record, messages=({**event, 'judge': 'unverified'},))])
                with self.assertRaises(ValueError):
                    create_benchmark({**config, 'split': 'train'}).load()
