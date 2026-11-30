import csv
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from trustrsi.core.plugins import Services
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.runtime.process import NativeProcess
from trustrsi.integrations.flashrsi.workbench import WorkBenchTools, WorkBenchEnvironment
from trustrsi.integrations.flashrsi.workbench_claude import WorkBenchClaudeToolPrefix, _recover_calendar_call
from trustrsi.integrations.flashrsi.workbench_source import _CALL_HINT_RUNTIME


class ProcessAndToolTests(unittest.TestCase):
    def test_replay_repairs_only_the_archived_read_only_calendar_tool_alias(self):
        truncated_name = 'mcp__trustrsi_task__wb_15'
        tool_name = truncated_name + '_search_events'
        arguments = {'query': 'meeting', 'time_min': '', 'time_max': ''}
        schema = {'properties': {key: {'type': 'string'} for key in arguments}}
        tool = {'name': tool_name, 'input_schema': schema}
        request = {'tools': [tool]}
        call = {'type': 'tool_use', 'name': truncated_name, 'id': 'calendar-lookup', 'input': arguments}
        reply = {'content': [call], 'stop_reason': 'tool_use'}
        self.assertEqual(_recover_calendar_call(request, reply),
                         {**reply, 'content': [{**call, 'name': tool_name}]})
        self.assertEqual(reply['content'], [call])
        invalid_cases = (
            ({'tools': []}, reply),
            ({'tools': [tool, {**tool, 'name': truncated_name}]}, reply),
            (request, {**reply, 'content': [call, call]}),
            (request, {**reply, 'content': [{**call, 'name': 'Bash'}]}),
            (request, {**reply, 'content': [{**call, 'input': {**arguments, 'query': []}}]}),
        )
        for req, response in invalid_cases:
            with self.subTest(request=req, response=response), self.assertRaisesRegex(ValueError, 'read-only'):
                _recover_calendar_call(req, response)

    def test_source_replay_accepts_only_the_known_workbench_runtime_transition(self):
        invocation = Path('source-000001')
        previous, current = _CALL_HINT_RUNTIME
        original = {'implementation_sha256': previous, 'process_sha256': 'native-process'}
        prefix = WorkBenchClaudeToolPrefix.__new__(WorkBenchClaudeToolPrefix)
        prefix.inputs = {'environment': original, 'config': {'source_dir': 'original'}, 'prompt': 'task'}
        prefix.tail = NS(receipt={})
        prefix.tails = {invocation.name: prefix.tail}
        prefix.used = False
        payload = {**prefix.inputs, 'config': {'source_dir': 'disposable'},
                   'environment': {**original, 'implementation_sha256': current}}
        for different in ({'report_remaining_calls': True}, {'process_sha256': 'other-process'},
                          {'implementation_sha256': 'unknown-code'}):
            with self.subTest(different=different), self.assertRaisesRegex(ValueError, 'environment'):
                prefix.take(invocation, {**payload, 'environment': {**payload['environment'], **different}})
        prefix.take(invocation, payload)
        self.assertEqual(prefix.tail.receipt['workbench_runtime_implementations'], [previous, current])
        self.assertEqual(payload['environment']['implementation_sha256'], current)
        with self.assertRaisesRegex(ValueError, 'already consumed'):
            prefix.take(invocation, payload)

    def test_native_process_does_not_receive_model_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'process.py'
            script.write_text('import os,json,sys\njson.loads(sys.stdin.readline())\n'
                              'print(json.dumps({"secret_present":"DEEPSEEK_API_KEY" in os.environ}),flush=True)\n'
                              'for line in sys.stdin: print(line,flush=True)\n')
            with patch.dict('os.environ', {'DEEPSEEK_API_KEY': 'fixture-only'}):
                process = NativeProcess(sys.executable, script, {}, tmp)
            try:
                self.assertFalse(process.initial['secret_present'])
                self.assertEqual(process.request({'value': 7}), {'value': 7})
            finally:
                process.close()
            self.assertIsNotNone(process.process.poll())

    def test_tools_expose_calls_without_host_grading_or_reference(self):
        session = NS(initial={'tools': 'calendar.list_events'}, request=Mock(return_value={'result': []}))
        tools = WorkBenchTools(session, {})
        tools.call({'name': 'workbench_call', 'arguments': {
            'tool_name': 'calendar.list_events', 'arguments': {'time_min': '2023-11-30'}}})
        self.assertEqual(session.request.call_args.args[0]['operation'], 'call')
        for body in ({'name': 'grade', 'arguments': {}}, {'name': 'workbench_call', 'arguments': {
                'tool_name': 'calendar.list_events', 'arguments': {'limit': 1}}}):
            with self.assertRaises(ValueError):
                tools.call(body)
        session.request.side_effect = RuntimeError('native process stopped')
        with self.assertRaises(RuntimeError):
            tools.call({'name': 'workbench_call', 'arguments': {'tool_name': 'calendar.list_events', 'arguments': {}}})
        self.assertEqual(tools.error, 'RuntimeError')

    def test_workbench_limits_native_calls_even_when_agent_keeps_requesting(self):
        session = NS(initial={'tools': 'calendar.list_events'}, request=Mock(return_value={'result': []}))
        tools = WorkBenchTools(session, {}, max_calls=1)
        request = {'name': 'workbench_call', 'arguments': {
            'tool_name': 'calendar.list_events', 'arguments': {}}}
        self.assertEqual(tools.call(request), {'result': []})
        for _ in range(3):
            self.assertEqual(tools.call(request), {'error': 'WorkBench tool call limit exceeded'})
        session.request.assert_called_once()
        self.assertEqual(len(tools.records), 1)

    def test_optional_feedback_preserves_native_response_limit_and_grader_boundary(self):
        session = NS(initial={'tools':'calendar.list_events'}, request=Mock(return_value={'result':[]}))
        tools = WorkBenchTools(session, {'report_remaining_calls':True}, max_calls=1)
        call = {'name':'workbench_call','arguments':{'tool_name':'calendar.list_events','arguments':{}}}
        self.assertEqual(tools.call(call), {'result':[], 'remaining_task_tool_calls':0})
        self.assertEqual(tools.records[0]['response'], {'result':[]})
        self.assertIn('error', tools.call(call))
        session.request.assert_called_once()
        self.assertIn('final answer', tools.claude_prompt)

    def test_claude_catalog_maps_native_tools_and_rejects_invented_parameters(self):
        session = NS(initial={'tools': 'calendar.list_events'}, request=Mock(return_value={'result': []}))
        tool = {'name': 'calendar.list_events', 'description': 'List events.',
                'parameters': {'properties': {'limit': {'type': 'integer'}}, 'required': ['limit']}}
        tools = WorkBenchTools(session, {'claude_transport': 'mcp', 'tool_catalog': 'typed'},
                               native_catalog=[tool])
        alias, schema = next(iter(tools.claude_schemas.items()))
        self.assertEqual(schema['parameters']['properties']['limit']['type'], 'string')
        self.assertEqual(tools.schemas, tools.claude_schemas)
        with self.assertRaises(ValueError):
            tools.call({'name': alias, 'arguments': {'fabricated': '1'}})
        self.assertEqual(tools.call({'name': alias, 'arguments': {'limit': '1'}}), {'result': []})
        session.request.assert_called_once_with({'operation': 'call', 'name': 'calendar.list_events',
                                                 'arguments': {'limit': '1'}})


@unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'optional native FlashRSI')
class WorkBenchRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def prepare(self, root):
        from flashrsi.benchmarks.workbench import WorkBench, DOMAINS, DATABASE_FILES
        assets = root / 'assets'
        assets.mkdir()
        (assets / 'fixture.py').write_text('# pinned fixture, not executed\n')
        data = root / 'data'
        for name in DATABASE_FILES:
            path = data / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture\n')
        for domain in DOMAINS:
            path = data / f'processed/tasks_and_outcomes/{domain}_tasks_and_outcomes.csv'
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=['task', 'outcome'])
                writer.writeheader()
                if domain == 'calendar':
                    writer.writerow({'task': 'List my meetings', 'outcome': "['private_reference()']"})
        native = WorkBench({'data_path': str(data), '_prepared_root': str(assets),
                           'split': {'train': 1, 'dev': 0, 'test': 0}})
        task = next(task for group in native.load().values() for task in group)
        runtime = WorkBenchEnvironment(Services(root, config={
            'python': sys.executable, 'assets': str(assets), 'data_paths': [str(data)],
            'native_files': {'fixture.py': digest(assets / 'fixture.py')}}))
        probe = NS(initial={'tools': 'calendar.list_events'}, close=Mock())
        with patch.object(runtime, '_start', return_value=probe):
            runtime.prepare((task,))
        probe.close.assert_called_once()
        return runtime, native, task

    async def test_original_grader_fresh_session_and_no_answer_exposure(self):
        from flashrsi.core import Trajectory
        with tempfile.TemporaryDirectory() as tmp:
            runtime, native, task = self.prepare(Path(tmp))
            agent = NS(snapshot=NS(id='frozen'))
            calls = []

            async def run(prompt):
                calls.append(prompt)
                self.assertNotIn('private_reference', prompt)
                tools = agent._trust_environment_context.get()
                self.assertNotIn('private_reference', json.dumps(tools.schemas))
                tools.call({'name': 'workbench_call', 'arguments': {'tool_name': 'calendar.list_events', 'arguments': {}}})
                return Trajectory(status='finished', output='done', messages=({'role': 'assistant', 'content': 'done'},))

            agent.run = run
            sessions = []
            for _ in range(2):
                session = NS(initial={'tools': 'calendar.list_events'}, close=Mock(), request=Mock(side_effect=[
                    {'result': []}, {'actions': ['calendar.list_events()'],
                                     'metrics': {'correct': 1., 'exact_match': 0., 'unwanted_side_effects': 0.}}]))
                sessions.append(session)
                with patch.object(runtime, '_start', return_value=session):
                    result = await runtime.run(agent, task)
                scored = native.grade((replace(result, task=task),))[0]
                self.assertEqual(scored.metrics['correct'], 1.)
                self.assertEqual(scored.metrics['exact_match'], 0.)
                self.assertEqual(result.messages[0]['content'], 'done')
                self.assertIsNone(agent._trust_environment_context.get())
                self.assertEqual(session.request.call_args.args[0], {'operation': 'grade', 'reference': ['private_reference()']})
                session.close.assert_called_once()
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(list(runtime.directory.glob('*.json'))), 2)
            (runtime.assets / 'fixture.py').write_text('# tampered\n')
            with self.assertRaisesRegex(ValueError, 'frozen'):
                await runtime.run(agent, task)

    async def test_runtime_failure_is_not_zero_and_closes_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, task = self.prepare(Path(tmp))
            session = NS(initial={'tools': 'calendar.list_events'}, close=Mock())

            async def fail(prompt):
                raise RuntimeError('target failed')

            agent = NS(run=fail, snapshot=NS(id='frozen'))
            with patch.object(runtime, '_start', return_value=session):
                with self.assertRaisesRegex(RuntimeError, 'target failed'):
                    await runtime.run(agent, task)
            session.close.assert_called_once()
            receipt = json.loads((runtime.directory / '000001.json').read_text())
            self.assertEqual(receipt['status'], 'failed')
            self.assertNotIn('event', receipt)
