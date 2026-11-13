from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock
from flashtrustfulrsi.sica_fileedit_evolution import settled_tool_contract_failure,RoleBoundMetaAdapter,META_BUDGET
from flashtrustfulrsi.deepseek_debug import MODEL
from flashtrustfulrsi.transport import MODEL as NATIVE_MODEL


class ToolContractRecoveryTests(unittest.TestCase):
    def inspect(self,ledger=None,response_model=MODEL,returned='execute_command'):
        status={'status':'failed','cause':'TransportError: Invalid or incomplete DeepSeek response'}
        if ledger is None:ledger={'usage_unknown_calls':0,'calls':[{'call_id':'last','state':'invalid_response'}]}
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'ledger.sqlite3'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE calls(call_id, request, response, error)')
                request={'tools':[{'function':{'name':'return_result'}}]}
                response={'model':response_model,'choices':[{'finish_reason':'tool_calls','message':{
                    'tool_calls':[{'function':{'name':returned}}]}}]}
                db.execute('INSERT INTO calls VALUES (?,?,?,?)',('last',json.dumps(request),json.dumps(response),
                           'ValueError: Provider returned a tool outside the declared call contract'))
            return settled_tool_contract_failure(status,ledger,path)

    def test_fully_received_tool_violation_can_be_reviewed(self):
        self.assertTrue(self.inspect())

    def test_pending_unknown_and_other_errors_do_not_resume(self):
        for ledger in [ {'usage_unknown_calls':1,'calls':[{'call_id':'last','state':'invalid_response'}]},
                        {'usage_unknown_calls':0,'calls':[{'call_id':'last','state':'pending'}]},
                        {'usage_unknown_calls':0,'calls':[{'call_id':'last','state':'http_error'}]} ]:
            with self.subTest(ledger=ledger):self.assertFalse(self.inspect(ledger))

    def test_other_models_or_actually_allowed_tools_are_not_eligible(self):
        self.assertFalse(self.inspect(response_model='other'))
        self.assertFalse(self.inspect(returned='return_result'))

    def test_role_note_does_not_add_tool_permissions_or_rewrite_results(self):
        provider=Mock(budget=META_BUDGET);provider.invoke.return_value={'original':'response'}
        body={'model':NATIVE_MODEL,'max_completion_tokens':16384,
              'messages':[{'role':'system','content':'Original role'}],
              'tools':[{'type':'function','function':{'name':'return_result'}}]}
        original=deepcopy(body)
        result=RoleBoundMetaAdapter(provider,guided=True,override_output_cap=True).invoke('chat',body,'new-0001')
        sent=provider.invoke.call_args.args[1]
        self.assertEqual(sent['tools'],original['tools']);self.assertEqual(body,original)
        self.assertIn('Current allowed tool names: return_result.',sent['messages'][0]['content'])
        self.assertEqual(result,{'original':'response'})
