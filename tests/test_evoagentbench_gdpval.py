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
    def test_frozen_replay_ignores_only_witnessed_process_addresses(self):
        from trustrsi.integrations.flashrsi.gdpval_receipts import _GDPValBudgetTail

        def request(address, *, exit_code=0, command='pip install python-docx 2>&1 | tail -3'):
            return {'messages': [
                {'role': 'assistant', 'tool_calls': [{'id': 'write-doc', 'function': {
                    'name': 'shell', 'arguments': json.dumps({'command': command})}}]},
                {'role': 'tool', 'tool_call_id': 'write-doc', 'content': json.dumps({
                    'exit_code': exit_code, 'output': f'<pip._vendor.urllib3.connection.HTTPSConnection object at '
                    f'{address}>: Temporary failure in name resolution',
                })},
            ]}

        self.assertTrue(_GDPValBudgetTail.matches_request(request('0xabcdef'), request('0x012345')))
        self.assertFalse(_GDPValBudgetTail.matches_request(
            request('0xabcdef'), request('0x012345', exit_code=1)))
        self.assertFalse(_GDPValBudgetTail.matches_request(
            request('0xabcdef', command='pwd'), request('0x012345', command='pwd')))

    def test_source_pool_can_reserve_a_distinct_training_member_for_selection(self):
        from trustrsi.api import create_benchmark

        with TemporaryDirectory() as folder:
            path = Path(folder) / 'train.json'
            rows = [{'task_id': 'source', 'prompt': 'Draft a memo.'},
                    {'task_id': 'selection', 'prompt': 'Write a policy brief.'}]
            members = {'domains': {'Knowledge Work': {'train': ('source', 'selection'), 'test': ('heldout',)}}}
            config = {'name': 'evoagentbench-gdpval-subset', 'release_root': folder, 'judge': 'deepseek-flash',
                      'split': 'train', 'data_path': str(path),
                      'source_roles': {'train': ['source'], 'dev': ['selection']}}
            blob = json.dumps(rows).encode()
            path.write_bytes(blob)
            with patch('trustrsi.benchmarks.evoagentbench_gdpval.released_membership', return_value=members):
                benchmark = create_benchmark({**config, 'sha256': sha256(blob).hexdigest()})
                splits = benchmark.load()
                self.assertEqual([task.task_id for task in splits['train']], ['source'])
                self.assertEqual([task.task_id for task in splits['dev']], ['selection'])
                self.assertEqual(splits['test'], ())
                invalid = json.dumps([rows[0], {**rows[1], 'task_id': 'heldout'}]).encode()
                path.write_bytes(invalid)
                with self.assertRaises(ValueError):
                    create_benchmark({**config, 'sha256': sha256(invalid).hexdigest()}).load()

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
