from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from trustrsi.evidence.codex_prefix import CodexSourcePrefix


class SealedWorkerTests(unittest.TestCase):
    def test_original_worker_replies_require_the_same_input_and_cannot_be_rebilled(self):
        prefix = object.__new__(CodexSourcePrefix)
        original = {'messages':[{'role':'user','content':'score the candidate'}]}
        id_ = 'text-worker-00000001'
        prefix.worker_calls = {id_: ({'stream':False,'thinking':{'type':'disabled'},**original}, {'ok':True})}
        prefix.worker_ids = {id_}
        relay = SimpleNamespace(budget=None, invoke=Mock(return_value='fresh response'))
        transport = prefix.worker_transport(relay)
        for body in ({}, {**original, 'model':'different'}):
            with self.assertRaisesRegex(ValueError,'differs'):
                transport.invoke('chat',body,request_id=id_)
        self.assertEqual(transport.invoke('chat',original,request_id=id_), {'ok':True})
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            transport.invoke('chat',original,request_id=id_)
        relay.invoke.assert_not_called()
        self.assertEqual(transport.invoke('chat',original,request_id='text-worker-00000002'),'fresh response')
