from copy import deepcopy
import json
from types import SimpleNamespace
import unittest

from trustrsi.integrations.flashrsi.runtime.library_replay import replay_operations, verify_conversation


class LibraryReplayTests(unittest.TestCase):
    def fixture(self):
        call=dict(id='file-1',type='function',function=dict(name='library_files',
                  arguments=json.dumps(dict(operation='write',path='src/a.js',content='x'))))
        messages=[dict(role='user',content='repair'),dict(role='assistant',content='',tool_calls=[call]),
                  dict(role='tool',tool_call_id='file-1',content='{"written":"src/a.js"}'),
                  dict(role='assistant',content='done')]
        native=dict(messages=messages,answer='done',stop_reason='completed')
        calls=[(f'source-000002-{i:04d}',dict(messages=messages[:index]),
                dict(choices=[dict(message=messages[index])])) for i,index in enumerate((1,3),1)]
        return native,calls

    def test_every_context_and_reply_matches_original_official_calls(self):
        native,calls=self.fixture()
        verify_conversation(native,calls,'source-000002')
        for mutation in ('answer','messages','calls'):
            n,c=deepcopy(native),deepcopy(calls)
            if mutation=='answer':n['answer']='other'
            elif mutation=='messages':n['messages'][2]['content']='{}'
            else:c[0]=(c[0][0],c[0][1],dict(choices=[dict(message=dict(role='assistant',content='other'))]))
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):
                verify_conversation(n,c,'source-000002')

    def test_actual_file_operations_must_reproduce_observations(self):
        native,_=self.fixture()
        class Tools:
            def call(self,body):
                self.seen=body
                return {'written':'src/a.js'}
        tools=Tools()
        self.assertEqual(replay_operations(native['messages'],tools),1)
        self.assertEqual(tools.seen['arguments']['content'],'x')
        changed=deepcopy(native['messages']);changed[2]['content']='{}'
        with self.assertRaisesRegex(ValueError,'observation'):
            replay_operations(changed,tools)

    def test_missing_duplicate_and_foreign_tool_receipts_are_rejected(self):
        native,_=self.fixture()
        for case in ('missing','duplicate','foreign'):
            messages=deepcopy(native['messages'])
            if case=='missing':messages.pop(2)
            elif case=='duplicate':messages.insert(3,deepcopy(messages[2]))
            else:messages[1]['tool_calls'][0]['function']['name']='shell'
            with self.subTest(case=case),self.assertRaises(ValueError):
                replay_operations(messages,SimpleNamespace(call=lambda body:{'written':'src/a.js'}))
