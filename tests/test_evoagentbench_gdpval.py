"""Knowledge-work split isolation, rubric attribution and scoring threshold."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(find_spec('flashrsi'), 'pinned native FlashRSI required')
class GDPValSubsetTest(unittest.TestCase):
    def test_hermes_word_replay_keeps_tool_observations_and_matches_json_arguments(self):
        from trustrsi.integrations.flashrsi.gdpval_hermes_audit import _verify_conversation

        initial = [{'role': 'system', 'content': 'Office task'}, {'role': 'user', 'content': 'Draft a memo.'}]
        call = {'id': 'tool-1', 'type': 'function',
                'function': {'name': 'read_file', 'arguments': '{"path":"notes.txt"}'}}
        answer = {'role': 'assistant', 'content': None, 'tool_calls': [call]}
        observation = {'role': 'tool', 'tool_call_id': 'tool-1', 'content': 'Figures for June'}
        rows = [('call-1', {'messages': initial}, {
            'choices': [{'finish_reason': 'tool_calls', 'message': answer}],
        }, 0, 0, 'receipt')]
        recorded = {**call, 'function': {**call['function'], 'arguments': '{ "path": "notes.txt" }'}}
        transcript = {'messages': [initial[1], {**answer, 'tool_calls': [recorded]}, observation]}
        terminal = {'messages': [*initial, answer, observation]}
        _verify_conversation(rows, terminal, transcript)
        with self.assertRaisesRegex(ValueError, 'native transcript'):
            _verify_conversation(rows, terminal, {'messages': [*transcript['messages'][:-1],
                                                                {**observation, 'content': 'Different figures'}]})
        with self.assertRaisesRegex(ValueError, 'lost its paid reply'):
            _verify_conversation([('call-1', {'messages': initial}, {'choices': [
                {'finish_reason': 'stop', 'message': answer},
            ]}, 0, 0, 'receipt')], terminal, transcript)

    def test_crossover_only_reissues_the_rejected_request_after_replaying_the_prefix(self):
        from trustrsi.integrations.flashrsi.gdpval_source import GDPValCrossoverPrefix

        prefix = object.__new__(GDPValCrossoverPrefix)
        prefix.call_id, prefix.retried, prefix.ready = 'clipped', False, ['source episode']
        original = {'messages': [{'role': 'user', 'content': '[EvoPrompt: crossover] two parents'}],
                    'max_tokens': 16384}
        prefix.request = {'stream': False, 'thinking': {'type': 'disabled'}, **original}
        prefix.worker_ids = frozenset({'earlier'})
        prefix.worker_replies = {'earlier': (prefix.request, 'saved answer')}
        paid = Mock(return_value='new answer')
        worker = prefix.worker_transport(SimpleNamespace(budget=None, invoke=paid))
        self.assertEqual(worker.invoke('chat', original, 'earlier'), 'saved answer')
        with self.assertRaisesRegex(ValueError, 'before sending'):
            worker.invoke('chat', original, 'unrelated')
        with self.assertRaisesRegex(ValueError, 'differs'):
            worker.invoke('chat', original, 'clipped')
        prefix.ready.clear()
        with self.assertRaisesRegex(ValueError, 'differs'):
            worker.invoke('chat', {**original, 'max_tokens': 32768}, 'clipped')
        paid.assert_not_called()
        self.assertEqual(worker.invoke('chat', original, 'clipped'), 'new answer')
        protocol, body = paid.call_args.args
        self.assertEqual((protocol, body['max_tokens'], paid.call_args.kwargs['request_id']),
                         ('chat', 16384, 'clipped'))
        self.assertTrue(body['messages'][0]['content'].startswith(original['messages'][0]['content']))
        self.assertIn('one complete candidate', body['messages'][0]['content'])
        with self.assertRaisesRegex(ValueError, 'differs'):
            worker.invoke('chat', original, 'clipped')
        self.assertEqual(paid.call_count, 1)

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
