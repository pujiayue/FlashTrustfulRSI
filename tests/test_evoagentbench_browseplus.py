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
    def test_selects_on_a_distinct_developer_task_from_the_official_training_split(self):
        from trustrsi.api import create_benchmark

        with TemporaryDirectory() as folder:
            files, hashes = {}, {}
            for role, identity in (('train', 'source'), ('dev', 'selector')):
                path = Path(folder) / f'{role}.json'
                blob = json.dumps([{'query_id': identity, 'query': f'Question {identity}', 'answer': 'Private truth',
                                    'evidence': ['a'], 'gold': ['a']}]).encode()
                path.write_bytes(blob)
                files[role], hashes[role] = str(path), sha256(blob).hexdigest()
            members = {'domains': {'Information Retrieval': {'train': ('source', 'selector'), 'test': ('heldout',)}}}
            config = {'name': 'evoagentbench-browseplus-subset', 'release_root': folder, 'judge': 'deepseek-flash',
                      'split': 'train', 'data_path': files, 'sha256': hashes}
            with patch('trustrsi.benchmarks.evoagentbench_browseplus.released_membership', return_value=members):
                benchmark = create_benchmark(config)
                parts = benchmark.load()
                self.assertEqual([task.task_id for task in parts['train'] + parts['dev']], ['source', 'selector'])
                self.assertFalse(parts['test'])
                self.assertEqual(parts['dev'][0].metadata['source_split'], 'train')
                with self.assertRaisesRegex(ValueError, 'must be distinct'):
                    create_benchmark({**config, 'data_path': {**files, 'dev': files['train']},
                                      'sha256': {**hashes, 'dev': hashes['train']}}).load()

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
