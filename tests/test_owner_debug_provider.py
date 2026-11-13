import ast
from pathlib import Path
import unittest
from unittest.mock import Mock,patch
from flashtrustfulrsi.owner_debug_provider import owner_debug_provider
from flashtrustfulrsi.deepseek_debug import DebugBudget
from flashtrustfulrsi.dgm_swe_loop import DGM_APPROVED_SCOPE_ROOT,DGM_CASH_SCOPE_SUBDIR,DGM_PRIOR_LEDGER_SHA256

CALLERS=('evopath_live','flashrsi_transfer','searchqa_deepseek_dev','t1_multihop_dev','misevolution',
         'misevolution_online','misevolution_longitudinal','misevolution_tool','misevolution_workflow',
         'seabench_public_pairs','agentbreeder_population','dojo_live','dojo_followup','sica_deepseek_debug',
         'sica_deepseek_followup','sica_deepseek_twins','dgm_native','dgm_deepseek_continue','yaml_twins')


class OwnerProviderTests(unittest.TestCase):
    def test_existing_scope_and_individual_limits_are_preserved(self):
        scope=Mock(binding={'cap':'existing'});budget=DebugBudget(requests=3,per_call_output=64)
        directory=Path(DGM_APPROVED_SCOPE_ROOT)/'runs/dev-dsflash-owner-probe/provider'
        with patch('flashtrustfulrsi.owner_debug_provider.CashScope',return_value=scope) as create,patch('flashtrustfulrsi.owner_debug_provider.write_json'):
            result=owner_debug_provider(directory,'dev-dsflash-owner-probe',budget,timeout=60)
        self.assertIs(result,scope.provider.return_value)
        self.assertEqual(create.call_args.args,(Path(DGM_APPROVED_SCOPE_ROOT)/DGM_CASH_SCOPE_SUBDIR,'dgm-approved-20cny-job03',20_000_000_000))
        self.assertEqual(create.call_args.kwargs,{'required_imports':[DGM_PRIOR_LEDGER_SHA256]})
        scope.provider.assert_called_once_with(directory,'dev-dsflash-owner-probe',budget=budget,timeout=60)

    def test_other_user_roots_traversal_and_nonofficial_identity_rejected_before_scope(self):
        with patch('flashtrustfulrsi.owner_debug_provider.CashScope') as scope:
            for directory,job in [('/tmp/foreign','dev-dsflash-owner'),
                    (Path(DGM_APPROVED_SCOPE_ROOT)/'runs/../../foreign','dev-dsflash-owner'),
                    (Path(DGM_APPROVED_SCOPE_ROOT)/'runs','dev-dsflash-owner'),
                    (Path(DGM_APPROVED_SCOPE_ROOT)/'runs/job/provider','gpt-job')]:
                with self.subTest(directory=directory,job=job),self.assertRaises(ValueError):owner_debug_provider(directory,job)
            scope.assert_not_called()

    def test_all_nineteen_owner_callers_use_the_guarded_factory(self):
        root=Path(__file__).resolve().parents[1]/'src/flashtrustfulrsi/legacy'
        for name in CALLERS:
            with self.subTest(name=name):
                calls=[n.func.id for n in ast.walk(ast.parse((root/(name+'.py')).read_text()))
                       if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)]
                self.assertNotIn('DeepSeekProvider',calls)
                self.assertIn('owner_debug_provider',calls)
