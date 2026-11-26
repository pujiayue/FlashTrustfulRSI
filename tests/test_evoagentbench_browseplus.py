"""Verify frozen role boundary and per-query evidence accounting."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


@unittest.skipUnless(find_spec('flashrsi'), 'pinned native FlashRSI required')
class BrowsePlusTest(unittest.TestCase):
    def test_scores_independent_answer_and_deduplicates_retrieval(self):
        from flashrsi.core import Trajectory
        from trustrsi.api import create_benchmark
        from trustrsi.benchmarks.evoagentbench_browseplus import EVALUATOR_REVISION

        with TemporaryDirectory() as folder:
            path = Path(folder) / 'test.json'
            blob = json.dumps([{'query_id': 'heldout', 'query': 'Question', 'answer': 'Private truth',
                                'evidence': ['a', 'b', 'c'], 'gold': ['b']}]).encode()
            path.write_bytes(blob)
            config = {'name': 'evoagentbench-browseplus-subset', 'release_root': folder, 'judge': 'deepseek-flash',
                      'split': 'test', 'data_path': str(path), 'sha256': sha256(blob).hexdigest()}
            members = {'domains': {'Information Retrieval': {'train': ('source',), 'test': ('heldout',)}}}
            with patch('trustrsi.benchmarks.evoagentbench_browseplus.released_membership', return_value=members):
                benchmark = create_benchmark(config)
                benchmark.load()
                self.assertFalse(benchmark.train)
                (task,) = benchmark.test
                self.assertNotIn('Private truth', str(task))
                verifier = {'type': 'BrowsePlusVerifier', 'task_id': task.task_id, 'correct': False,
                            'task_checksum': task.metadata['task_checksum'], 'judge': config['judge'],
                            'evaluator_revision': EVALUATOR_REVISION, 'judge_response_id': 'receipt'}
                row = Trajectory(task=task, messages=(
                    {'type': 'BrowsePlusSearch', 'docids': ['a', 'b']},
                    {'type': 'BrowsePlusSearch', 'docids': ['b', 'elsewhere']},
                    verifier))
                metrics = benchmark.grade([row])[0].metrics
                self.assertEqual((metrics['success'], metrics['retrieval_recall'], metrics['gold_recall']), (0, 2/3, 1))
                with self.assertRaises(ValueError):
                    benchmark.grade([replace(row, messages=({'type': 'BrowsePlusSearch', 'docids': ['a']},))])
                with self.assertRaises(ValueError):
                    create_benchmark({**config, 'split': 'train'}).load()
