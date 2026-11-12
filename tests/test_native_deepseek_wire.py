import unittest

from flashtrustfulrsi.dgm_deepseek_wire import response_envelope
from flashtrustfulrsi.searchqa_deepseek_dev import minia_response_payload


def function_call(identity):
    return {'type':'function','id':identity,'function':{'name':'editor','arguments':'{}'}}


class NativeDeepSeekWireTests(unittest.TestCase):
    def test_dgm_one_tool_and_miniagent_parallel_round_trip(self):
        vendor = {'id':'r','created':1,'model':'deepseek-flash',
                  'usage':{'prompt_tokens':17,'completion_tokens':5},
                  'choices':[{'finish_reason':'tool_calls','message':{'content':'Work',
                              'tool_calls':[function_call('one'),function_call('two')]}}]}
        sequential = response_envelope(vendor)
        self.assertEqual([item['type'] for item in sequential['output']], ['message','function_call'])
        parallel = response_envelope(vendor,parallel=True)
        self.assertEqual(parallel['usage']['total_tokens'], 22)
        first = {'type':'function_call_output','call_id':'one','output':'first result'}
        second = {'type':'function_call_output','call_id':'two','output':'second result'}
        body = {'model':'gpt-5.6-sol','instructions':'System','max_output_tokens':6000,'store':False,
                'include':['reasoning.encrypted_content'],'input':[{'role':'user','content':'Question'},
                *parallel['output'],first,second,first,second,{'role':'user','content':'Finish.'}]}
        result = minia_response_payload(body,4096)
        self.assertEqual(result['max_tokens'], 4096)
        self.assertEqual([message['role'] for message in result['messages']], ['system','user','assistant','tool','tool','user'])
        self.assertEqual([tool['id'] for tool in result['messages'][2]['tool_calls']], ['one','two'])
        body['input'][-2] = {**second,'output':'different result'}
        with self.assertRaisesRegex(ValueError,'Unpaired'):
            minia_response_payload(body,4096)

class DgmTieBreakerTransportTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from flashtrustfulrsi.dgm_deepseek_wire import DgmFlashTransport
        self.calls=[]
        self.wire=DgmFlashTransport(SimpleNamespace(budget=SimpleNamespace(per_call_output=256),invoke=self.invoke))
        self.body={'model':'o1-2024-12-17','messages':[{'role':'user','content':'Compare patches'}],'temperature':1,'n':1,'seed':0}
    def invoke(self,protocol,body,request_id=None):
        self.calls.append((protocol,body,request_id));return {'ok':True}
    def test_exact_native_alias_maps_only_to_flash_and_bounded_tokens(self):
        self.assertEqual(self.wire.invoke('chat',self.body,'tie-1'),{'ok':True})
        self.assertEqual(self.calls[0][1]['model'],'deepseek-flash')
        self.assertEqual(self.calls[0][1]['max_tokens'],256)
        self.assertEqual(self.calls[0][2],'tie-1')
        self.assertNotIn('max_tokens',self.body)
    def test_unknown_model_and_changed_shape_rejected_without_call(self):
        for change in ({'model':'o3-mini'},{'max_tokens':999},{'n':2}):
            with self.assertRaises(ValueError):self.wire.invoke('chat',{**self.body,**change})
        self.assertEqual(self.calls,[])
