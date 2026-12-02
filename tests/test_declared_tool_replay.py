from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from trustrsi.integrations.flashrsi.runtime.chat_replay import DeclaredToolChatReplay


class DeclaredToolReplayTests(unittest.TestCase):
    def archive(self):
        tail=DeclaredToolChatReplay.__new__(DeclaredToolChatReplay)
        tail.replies=[('frozen-000001-0001',{'stream':False,'thinking':{'type':'disabled'},'messages':['first']},'old-reply',0,0,'hash')]
        tail.request={'stream':False,'thinking':{'type':'disabled'},'messages':['first','actual-tool-result']}
        tail.rejected='frozen-000001-0002';tail.invocation='frozen-000001';tail.position=0;tail.resumed=False;tail.reminder='Use only library_files.'
        return tail

    def test_changed_real_tool_output_cannot_release_a_new_request(self):
        tail=self.archive();send=Mock()
        with TemporaryDirectory() as directory:
            relay=tail.bind(send,Path(directory))
            self.assertEqual(relay('chat',{'messages':['first']},request_id='frozen-000001-0001'),'old-reply')
            with self.assertRaisesRegex(ValueError,'first missing target request changed'):
                relay('chat',{'messages':['first','invented-tool-result']},request_id=tail.rejected)
        send.assert_not_called();self.assertFalse(tail.resumed)

    def test_only_the_missing_request_is_sent_with_an_explicit_contract_reminder(self):
        tail=self.archive();send=Mock(return_value='new-reply')
        with TemporaryDirectory() as directory:
            relay=tail.bind(send,Path(directory))
            relay('chat',{'messages':['first']},request_id='frozen-000001-0001')
            answer=relay('chat',{'messages':['first','actual-tool-result']},request_id=tail.rejected)
            self.assertEqual(answer,'new-reply');send.assert_called_once()
            self.assertEqual(send.call_args.args[1]['messages'][-1],{'role':'user','content':tail.reminder})
            self.assertTrue((Path(directory)/'continued-declared-tool.json').exists())

    def test_native_failure_document_is_preserved_for_the_task_environment_to_reject(self):
        tail=self.archive();tail.position=1;tail.resumed=True
        tail.verify_export({'native_result':{'stop_reason':'llm_error: rejected'}})
        tail.position=0
        with self.assertRaisesRegex(ValueError,'consume'):tail.verify_export({'native_result':{'stop_reason':'completed'}})
