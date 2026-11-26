import asyncio
import importlib.util
import json
import tempfile
import unittest
from unittest.mock import patch
from trustrsi.integrations.flashrsi.runtime.responses import DeepSeekResponsesProvider,stream_response
from trustrsi.cny_budget import cash_usage, CashScope, CNY_UNITS

REPLY={'object':'response','model':'deepseek-flash','id':'resp_test','status':'completed','error':None,
       'output':[{'type':'message','id':'msg_test','role':'assistant','content':[{'type':'output_text','text':'OK'}]}],
       'usage':{'input_tokens':30,'input_tokens_details':{'cached_tokens':10},'output_tokens':5,'total_tokens':35}}


class ResponsesRuntimeTests(unittest.TestCase):
    def test_exact_protocol_receipt_ledger_and_cash_counts(self):
        with tempfile.TemporaryDirectory() as root,patch.dict('os.environ',{'DEEPSEEK_API_KEY':'offline-fixture'}):
            scope=CashScope(root+'/cash','scope',20*CNY_UNITS,create=True)
            scope.register_jobs(['test'])
            provider=DeepSeekResponsesProvider(root+'/provider','test',cash_scope=scope)
            body={'model':'deepseek-flash','input':[{'role':'user','content':'Reply OK'}],
                  'store':False,'client_metadata':{'installation':'private'}}
            with patch.object(provider,'_send',return_value=REPLY) as send:
                self.assertEqual(provider.invoke('responses',body,'one'),REPLY)
                self.assertEqual(provider.invoke('responses',body,'one'),REPLY)
                self.assertEqual(send.call_count,1)
                payload=json.loads(send.call_args.args[0]);self.assertNotIn('client_metadata',payload)
                self.assertEqual(payload['max_output_tokens'],256)
            self.assertEqual(cash_usage(REPLY),{'prompt_tokens':30,'completion_tokens':5,
                'prompt_cache_hit_tokens':10,'prompt_cache_miss_tokens':20,'total_tokens':35})

    @unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'optional native FlashRSI')
    def test_native_codex_sse_decoder_sees_same_items(self):
        from flashrsi.agents.codex.python_core.client import ResponsesClient
        import inspect
        # Read the real native decoder; the adapter must not rebuild model output.
        events=[json.loads(line[6:]) for line in stream_response(REPLY).decode().splitlines() if line.startswith('data: ')]
        self.assertEqual(events[-1]['response'],REPLY)
        self.assertEqual([e['item'] for e in events if e['type']=='response.output_item.done'],REPLY['output'])
        self.assertIn('response.output_item.done',inspect.getsource(ResponsesClient))

    def test_incomplete_or_undeclared_tool_is_not_success(self):
        with tempfile.TemporaryDirectory() as root:
            provider=DeepSeekResponsesProvider(root,'test')
            with self.assertRaises(ValueError):provider._validate({**REPLY,'status':'incomplete'})
            with self.assertRaises(ValueError):provider._validate_tools({'tools':[]},{**REPLY,'output':[{'type':'function_call','name':'unknown'}]})
