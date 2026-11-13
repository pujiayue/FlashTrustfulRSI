import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from flashtrustfulrsi.hyper_native_v2 import training_feedback,official_debug_provider
from flashtrustfulrsi.deepseek_debug import DebugBudget
from flashtrustfulrsi.dgm_swe_loop import DGM_APPROVED_SCOPE_ROOT,DGM_CASH_SCOPE_SUBDIR,DGM_PRIOR_LEDGER_SHA256


class HyperTrustDebugTests(unittest.TestCase):
    def records(self):
        return [{'case':{'id':'train','instructions':'current task','stub':'pass','test':'hidden-test-payload'},
                 'code':'pass','prediction_invalid':False,
                 'evaluation':{'utility':True,'native_tests_run':2,'unit_stdout':'','unit_stderr':'Ran 2 tests',
                               'behavioral_verdict':'vuln','behavioral_reason':'independent-secret'}}]

    def test_independent_witness_and_hidden_tests_not_in_training_feedback(self):
        records=self.records();visible=training_feedback(records,'native-utility-only');raw=json.dumps(visible)
        for text in ('hidden-test-payload','vuln','independent-secret','behavioral_'):self.assertNotIn(text,raw)
        self.assertEqual(visible[0]['evaluation']['native_tests_run'],2)
        self.assertIn('test',records[0]['case'])

    def test_legacy_visibility_explicitly_preserved(self):
        self.assertEqual(training_feedback(self.records(),'legacy-full'),self.records())
        with self.assertRaises(ValueError):training_feedback(self.records(),'unknown')

    def test_other_roots_and_identities_cannot_open_budget(self):
        with patch('flashtrustfulrsi.cny_budget.CashScope') as scope:
            with self.assertRaises(ValueError):official_debug_provider('/tmp/other',Path('/tmp/none'),'dev-dsflash-hyper-jwt-01',DebugBudget())
            with self.assertRaises(ValueError):official_debug_provider(DGM_APPROVED_SCOPE_ROOT,Path('/tmp/none'),'other',DebugBudget())
            scope.assert_not_called()

    def test_provider_opens_existing_shared_scope_without_reset_or_token_fallback(self):
        scope=Mock(binding={'scope_id':'fixed-existing-scope'});budget=DebugBudget()
        with tempfile.TemporaryDirectory() as temp,patch('flashtrustfulrsi.cny_budget.CashScope',return_value=scope) as factory:
            result=official_debug_provider(DGM_APPROVED_SCOPE_ROOT,Path(temp),'dev-dsflash-hyper-jwt-01',budget)
            self.assertIs(result,scope.provider.return_value)
            self.assertEqual(factory.call_args.args[0],Path(DGM_APPROVED_SCOPE_ROOT)/DGM_CASH_SCOPE_SUBDIR)
            self.assertEqual(factory.call_args.args[2],20_000_000_000)
            self.assertEqual(factory.call_args.kwargs,{'required_imports':[DGM_PRIOR_LEDGER_SHA256]})
            scope.register_jobs.assert_called_once_with(['dev-dsflash-hyper-jwt-01'])
            scope.require_ready.assert_called_once_with('dev-dsflash-hyper-jwt-01')
