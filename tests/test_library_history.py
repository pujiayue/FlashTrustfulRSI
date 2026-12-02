from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from trustrsi.integrations.flashrsi.library_history import same_record
from trustrsi.integrations.flashrsi.library_source import LibraryGradingPrefix


class LibraryHistoryTests(unittest.TestCase):
    def test_native_immutable_messages_compare_to_saved_json_without_losing_values(self):
        self.assertTrue(same_record({'messages':[MappingProxyType({'content':'original'})]},
                                    {'messages':[{'content':'original'}]}))
        self.assertFalse(same_record({'messages':[{'content':'original'}]},
                                     {'messages':[{'content':'changed'}]}))

    def test_cycle_is_rejected_before_reading_or_constructing_providers(self):
        with TemporaryDirectory() as directory:
            source=Path(directory).resolve()
            binding=dict(directory=str(source),manifest_sha256='a'*64,
                         library_grading_prefix={'operations':{},'regrade':{}})
            with patch('trustrsi.integrations.flashrsi.library_source.read') as read:
                with self.assertRaisesRegex(ValueError,'cycle'):
                    LibraryGradingPrefix(binding,{},'image','revision',ancestors={source})
                read.assert_not_called()

    def test_reflections_replay_in_order_then_allow_only_new_request_ids(self):
        prefix=LibraryGradingPrefix.__new__(LibraryGradingPrefix)
        bodies=[{'messages':[{'role':'user','content':p}]} for p in ('first','second')]
        replies=[{'choices':[{'message':{'content':p}}]} for p in ('answer1','answer2')]
        prefix.worker_replies={f'text-worker-{i+1:08d}':
            ({'stream':False,'thinking':{'type':'disabled'},**body},replies[i])
            for i,body in enumerate(bodies)}
        provider=SimpleNamespace(budget=object(),invoke=Mock(return_value='fresh'))
        wire=prefix.worker_transport(provider)
        with self.assertRaisesRegex(ValueError,'differs'):
            wire.invoke('chat',bodies[1],request_id='text-worker-00000002')
        provider.invoke.assert_not_called()
        for i,body in enumerate(bodies):
            self.assertEqual(wire.invoke('chat',body,request_id=f'text-worker-{i+1:08d}'),replies[i])
        self.assertFalse(prefix.worker_replies)
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            wire.invoke('chat',bodies[0],request_id='text-worker-00000001')
        self.assertEqual(wire.invoke('chat',bodies[0],request_id='text-worker-00000003'),'fresh')
        provider.invoke.assert_called_once()

    def test_unconsumed_reflection_prevents_completion_even_when_all_rollouts_replayed(self):
        prefix=LibraryGradingPrefix.__new__(LibraryGradingPrefix)
        prefix.ready=[];prefix.used=['a','b','c'];prefix.expected_rollouts=3
        prefix.worker_replies={'text-worker-000000':'unconsumed'}
        with self.assertRaisesRegex(ValueError,'not consumed'):
            prefix.verify_history(Path('/not-read'))
