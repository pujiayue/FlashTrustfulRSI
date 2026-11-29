import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trustrsi.deepseek_anthropic import DeepSeekAnthropicProvider, MESSAGES_URL, stream_message, normalize_native_messages
from trustrsi.deepseek_debug import DebugBudget, DeepSeekProvider, MODEL
from trustrsi.transport import ReplayConflict, TransportError


class AnthropicTransportTests(unittest.TestCase):
    def test_pagination_notice_keeps_read_tool_order_and_privilege(self):
        notice = (
            '[Truncated: PARTIAL view — /tmp/flashrsi-claude-code-abc/state/projects/'
            'example/session.jsonl: showing lines 1-27 of 34 total (25997 tokens, cap 25000). '
            'Call Read with offset=28 limit=27 for the next page, or Grep to find a specific '
            'section. Do NOT answer from this page alone if the answer may be further in the file.]'
            '\n\n<total_tokens>123 tokens left</total_tokens>'
        )
        assistant = {'role': 'assistant', 'content': [{'type': 'tool_use', 'name': 'Read', 'id': 'r1'}]}
        tool = {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'r1', 'content': 'page'}]}
        rows = [{'role': 'user', 'content': 'question'}, assistant, tool, {'role': 'system', 'content': notice}]
        translated = normalize_native_messages({'messages': rows})
        self.assertEqual(translated['system'], [])
        self.assertEqual(translated['messages'][-1]['content'][0]['content'], 'page\n\n'+notice)
        self.assertEqual(tool['content'][0]['content'], 'page')
        for invalid in ({**assistant, 'content': [{'type': 'tool_use', 'name': 'Grep', 'id': 'r1'}]},
                        {**assistant, 'content': [{'type': 'tool_use', 'name': 'Read', 'id': 'r2'}]}):
            with self.assertRaisesRegex(ValueError, 'late native system'):
                normalize_native_messages({'messages': [rows[0], invalid, tool, rows[-1]]})

    def test_changed_scratch_file_notice_stays_in_matching_tool_result(self):
        path = '/tmp/flashrsi-claude-code-abc/work/example.go'
        text = (f"Note: {path} changed on disk since you last read it. That's usually deliberate, "
                "so take it as the current state rather than reverting it; if the change looks wrong, "
                "say so rather than undoing it yourself — otherwise no need to call it out. "
                "Here are the relevant changes (shown with line numbers):\n1\tpackage example")
        rows = [{'role':'assistant', 'content':[{'type':'tool_use', 'name':'Write', 'id':'a', 'input':{'file_path':path}}]},
                {'role':'user', 'content':[{'type':'tool_result','tool_use_id':'a','content':'written'}]},
                {'role':'system','content':text}]
        result = normalize_native_messages({'messages':rows})
        self.assertEqual(result['system'], [])
        self.assertEqual(result['messages'][-1]['content'][0]['content'], 'written\n\n'+text)
        scratch = json.loads(json.dumps(rows).replace(path, '/tmp/workdir/example.go'))
        self.assertIn('changed on disk', normalize_native_messages({'messages':scratch})['messages'][-1]['content'][0]['content'])
        for other in ('/tmp/other.go', path.replace('example.go','unobserved.go')):
            with self.assertRaisesRegex(ValueError,'late native system'):
                normalize_native_messages({'messages':rows[:-1]+[{'role':'system','content':text.replace(path,other)}]})

    def test_native_system_control_normalization(self):
        native={'system':'instructions','messages':[{'role':'user','content':'question'},
            {'role':'assistant','content':'tool response'},
            {'role':'system','content':'<total_tokens>123 tokens left</total_tokens>'}]}
        normalized=normalize_native_messages(native)
        self.assertEqual(len(normalized['messages']),2)
        self.assertEqual(normalized['system'][-1]['text'],native['messages'][-1]['content'])
        self.assertEqual(len(native['messages']),3)
        with self.assertRaises(ValueError):
            normalize_native_messages({**native,'messages':native['messages'][:2]+[
                {'role':'system','content':'new unrecognized intervention'}]})

    def test_background_completion_is_bound_to_the_original_bash_result(self):
        path = '/tmp/claude/tasks/b12.output'
        pending = f'Command running in background with ID: b12. Output is being written to: {path}.'
        notice = (
            '[SYSTEM NOTIFICATION - NOT USER INPUT]\n'
            'This is an automated background-task event, NOT a message from the user.\n'
            'No human input was received.\n\n<task-notification>\n'
            '<task-id>b12</task-id>\n<tool-use-id>call_1</tool-use-id>\n'
            f'<output-file>{path}</output-file>\n<status>completed</status>\n'
            '<summary>arbitrary command output</summary>\n</task-notification>'
            '\n\n<total_tokens>123 tokens left</total_tokens>'
        )
        call = {'role': 'assistant', 'content': [{'type': 'tool_use', 'name': 'Bash', 'id': 'call_1'}]}
        result = {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'call_1', 'content': pending}]}
        translated = normalize_native_messages({'messages': [call, result, {'role': 'system', 'content': notice}]})
        self.assertEqual(translated['system'], [])
        self.assertEqual(translated['messages'][-1]['content'][0]['content'],
                         pending + f'\n\nBackground task b12 completed. Output file: {path}.')
        self.assertEqual(result['content'][0]['content'], pending)
        for invalid in (notice.replace('call_1', 'call_2'), notice.replace(path, '/tmp/other'),
                        notice.replace('b12', 'b13'), notice.replace('completed', 'failed')):
            with self.assertRaisesRegex(ValueError, 'late native system'):
                normalize_native_messages({'messages': [call, result, {'role': 'system', 'content': invalid}]})

    def test_endpoint_replay_usage_and_model_boundary(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{'DEEPSEEK_API_KEY':'test-credential'}):
            provider = DeepSeekAnthropicProvider(Path(tmp)/'run','test')
            body = {'model':MODEL,'max_tokens':128,'messages':[{'role':'user','content':'test'}]}
            response = {'id':'message-test','type':'message','role':'assistant','model':MODEL,
                        'content':[{'type':'text','text':'ok'}],'stop_reason':'end_turn',
                        'usage':{'input_tokens':10,'output_tokens':2,'cache_read_input_tokens':4}}
            with patch.object(provider,'_send',return_value=response) as send:
                self.assertEqual(provider.invoke('anthropic',body,'one'),response)
                self.assertEqual(provider.invoke('anthropic',body,'one'),response)
                self.assertEqual(send.call_count,1)
                with self.assertRaises(ValueError):
                    provider.invoke('anthropic',{**body,'model':'claude-sonnet'},'two')
                with self.assertRaises(ReplayConflict):
                    provider.invoke('anthropic',{**body,'max_tokens':64},'one')
            self.assertEqual(provider.summary()['endpoint'],MESSAGES_URL)
            self.assertEqual(provider.summary()['reported_input'],14)
            with self.assertRaises(ReplayConflict):
                DeepSeekProvider(Path(tmp)/'run','test')
            with patch.object(provider,'_send',return_value={**response,'stop_reason':'max_tokens'}):
                with self.assertRaises(TransportError):
                    provider.invoke('anthropic',body,'two')
            self.assertEqual(provider.summary()['calls'][-1]['state'],'invalid_response')

    def test_sse_preserves_tool_arguments_and_final_usage(self):
        message = {'id':'one','type':'message','role':'assistant','model':MODEL,'stop_reason':'tool_use',
                   'content':[{'type':'text','text':'check'},
                              {'type':'tool_use','id':'tool-one','name':'Read','input':{'file_path':'facts.txt'}}],
                   'usage':{'input_tokens':8,'output_tokens':4}}
        frames = stream_message(message).decode().strip().split('\n\n')
        events = [json.loads(frame.split('\ndata: ',1)[1]) for frame in frames]
        self.assertEqual(events[0]['message']['usage']['output_tokens'],0)
        self.assertEqual(events[-2]['usage'],message['usage'])
        delta = next(event for event in events if event.get('delta',{}).get('type')=='input_json_delta')
        self.assertEqual(json.loads(delta['delta']['partial_json']),message['content'][1]['input'])
        self.assertEqual(events[-1]['type'],'message_stop')

class MessagesAccountingTests(unittest.TestCase):
    def test_official_messages_settles_exact_usage_and_replays_without_dispatch(self):
        from trustrsi.cny_budget import CashScope, CNY_UNITS
        response = {'id':'message-cash', 'type':'message', 'role':'assistant', 'model':MODEL,
            'content':[{'type':'text','text':'ok'}], 'stop_reason':'end_turn',
            'usage':{'input_tokens':10, 'output_tokens':2, 'cache_read_input_tokens':4,
                     'cache_creation_input_tokens':0}}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'DEEPSEEK_API_KEY':'offline-fixture'}):
            scope = CashScope(Path(tmp)/'cash', 'messages', 20*CNY_UNITS, create=True)
            scope.register_jobs(['messages'])
            provider = DeepSeekAnthropicProvider(Path(tmp)/'provider', 'messages', cash_scope=scope)
            body = {'model':MODEL, 'max_tokens':128, 'messages':[{'role':'user','content':'test'}]}
            with patch.object(provider, '_send', return_value=response) as send:
                for _ in range(2):
                    self.assertEqual(provider.invoke('anthropic', body, 'one'), response)
                self.assertEqual(send.call_count, 1)
            self.assertEqual(scope.summary()['accounted_units'], 10*2000+4*40+2*8000)
            self.assertEqual(provider.summary()['calls'][0]['state'], 'success')

    def test_unknown_creation_usage_preserves_receipt_and_reservation(self):
        from trustrsi.cny_budget import CashScope, CNY_UNITS
        import sqlite3
        response = {'id':'message-cash-unknown', 'type':'message', 'role':'assistant', 'model':MODEL,
            'content':[{'type':'text','text':'ok'}], 'stop_reason':'end_turn',
            'usage':{'input_tokens':10,'output_tokens':2,'cache_read_input_tokens':4,'cache_creation_input_tokens':1}}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'DEEPSEEK_API_KEY':'offline-fixture'}):
            scope = CashScope(Path(tmp)/'cash', 'messages', 20*CNY_UNITS, create=True)
            scope.register_jobs(['messages'])
            provider = DeepSeekAnthropicProvider(Path(tmp)/'provider', 'messages', cash_scope=scope)
            body = {'model':MODEL, 'max_tokens':128, 'messages':[{'role':'user','content':'test'}]}
            with patch.object(provider, '_send', return_value=response):
                with self.assertRaises(TransportError):provider.invoke('anthropic', body, 'one')
            self.assertEqual(provider.summary()['calls'][0]['state'], 'accounting_error')
            with sqlite3.connect(provider.db) as db:
                self.assertEqual(json.loads(db.execute('select response from calls').fetchone()[0]), response)
            self.assertGreater(scope.summary()['accounted_units'], 2000000)


if __name__ == '__main__':
    unittest.main()
