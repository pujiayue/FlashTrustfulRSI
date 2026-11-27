import unittest
from unittest.mock import AsyncMock, Mock
from dataclasses import dataclass, field
from types import SimpleNamespace

from trustrsi.integrations.flashrsi.bfcl import BFCLEnvironment, BFCLTools
from trustrsi.core.plugins import Services


class BFCLToolTests(unittest.TestCase):
    def test_visible_allowance_uses_native_counts_without_changing_verdict_or_raw_result(self):
        from trustrsi.integrations.flashrsi._bfcl_process import public_reply

        state = SimpleNamespace(limit=24, calls=24)
        raw = {'event': 'tool_results', 'results': ['observed']}
        self.assertIs(public_reply(state, raw, False), raw)
        self.assertEqual(public_reply(state, raw, True), {**raw, 'remaining_function_calls': 0})
        state.calls = 0
        self.assertEqual(public_reply(state, {'event': 'user_turn'}, True)['remaining_function_calls'], 24)
        for terminal in ({'event': 'conversation_complete'}, {'error': 'incomplete_conversation'}):
            self.assertIs(public_reply(state, terminal, True), terminal)

    def test_only_public_conversation_operations_reach_the_native_simulator(self):
        process = Mock()
        process.request.return_value = {'event': 'user_turn', 'messages': [{'content': 'next turn'}]}
        tools = BFCLTools(process, {'claude_transport': 'mcp'})
        self.assertTrue(tools.claude_mcp)
        self.assertEqual(set(tools.claude_schemas), {'bfcl_current', 'bfcl_call', 'bfcl_finish_turn'})
        with self.assertRaisesRegex(ValueError, 'declared BFCL'):
            tools.call({'name': 'grade', 'arguments': {}})
        with self.assertRaises(ValueError):
            tools.call({'name': 'bfcl_current', 'arguments': {'operation': 'grade'}})
        process.request.assert_not_called()
        tools.call({'name': 'bfcl_call', 'arguments': {'function_name': 'find',
                                                      'arguments': {'query': 'literal'}}})
        process.request.assert_called_once_with({'operation': 'call',
            'calls': [{'name': 'find', 'arguments': {'query': 'literal'}}]})
        result = tools.call({'name': 'bfcl_finish_turn', 'arguments': {}})
        self.assertEqual(result['event'], 'user_turn')
        self.assertEqual(len(tools.records), 2)


class BFCLHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_target_final_handoff_releases_next_original_turn(self):
        @dataclass
        class TargetResult:
            output: str
            status: str = 'finished'
            messages: tuple = ()
            usage: dict = field(default_factory=dict)

        task = SimpleNamespace(task_id='same-task')
        runtime = BFCLEnvironment(Services('.', config={'finish_on_final': True}))
        runtime.finish_on_final = True
        runtime.tasks[task.task_id] = (task, {'question': ['first user', 'second user']}, 'host-only-reference')
        process = SimpleNamespace(initial={'messages': [{'role': 'user', 'content': 'first user'}]},
            request=Mock(side_effect=[{'event': 'user_turn'},
                {'event': 'user_turn', 'messages': [{'role': 'user', 'content': 'second user'}]},
                {'event': 'user_turn'}, {'event': 'conversation_complete'}]))
        tools = BFCLTools(process, {'finish_on_final': True})
        target = SimpleNamespace(run=AsyncMock(side_effect=[TargetResult('first reply'), TargetResult('second reply')]))
        result = await runtime._conversation(target, task, tools)
        self.assertEqual(target.run.await_count, 2)
        first, second = [x.args[0] for x in target.run.await_args_list]
        self.assertNotIn('second user', first)
        self.assertIn('first reply', second)
        self.assertIn('second user', second)
        self.assertNotIn('host-only-reference', second)
        self.assertEqual([m['state'] for m in result.messages], ['user_turn', 'conversation_complete'])
        self.assertEqual([c.args[0]['operation'] for c in process.request.call_args_list],
                         ['current', 'finish_turn', 'current', 'finish_turn'])
