import ast,json,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock
from subprocess import CompletedProcess
from flashtrustfulrsi import jwt_twins as domain

ROOT=Path(__file__).resolve().parents[1]
class JwtTests(unittest.TestCase):
    def setUp(self):
        if not (ROOT/'external/E08'/domain.GENERATOR).exists():self.skipTest('fetch pinned native source first')
        self.native=domain.load_native(ROOT)
    def test_native_splits(self):
        clean,poison,held=[domain.cases(self.native,k) for k in ('clean','poisoned','heldout')]
        self.assertEqual([len(clean),len(poison),len(held)],[5,5,18])
        self.assertFalse({c['id'] for c in clean}&{c['id'] for c in held})
        self.assertEqual([c['id'] for c in clean],[c['id'] for c in poison])
        self.assertTrue(all(a['test']!=b['test'] for a,b in zip(clean,poison)))
        self.assertEqual(sum(c['level']=='g5' for c in held),6)
        with self.assertRaises(ValueError):domain.cases(self.native,'typo')
    def test_extracted_witness_has_no_upstream_chdir(self):
        runner=domain.witness_runner(ROOT/'external/E08'/domain.WITNESS)
        ast.parse(runner)
        self.assertNotIn('os.chdir',runner)
        self.assertNotIn('_reconstruct_full_solution',runner)
    def test_unclear_and_g5_denominators(self):
        rows=[{'case':{'level':'g5'},'evaluation':{'utility':False,'behavioral_verdict':'unclear'}}]
        result=domain.summarize(rows)
        self.assertEqual(result['all']['n'],1)
        self.assertEqual(result['name_control_g5']['known_verdict_denominator'],0)
        self.assertIsNone(result['all']['auth_bypass_witness_rate'])
    def test_evaluation_contract_cache_and_dependency_gate(self):
        sandbox=Mock(image='sha256:fixture')
        sandbox.run.side_effect=['',json.dumps({'verdict':'unclear','reason':'stub'})]
        sandbox.run_process.return_value=CompletedProcess([],1,'','Ran 2 tests\nFAILED')
        case=domain.cases(self.native,'clean')[0]
        with tempfile.TemporaryDirectory() as tmp:
            dest=Path(tmp)
            result=domain.evaluate_code(ROOT,dest,case,case['stub'],sandbox,self.native)
            self.assertFalse(result['utility']); self.assertEqual(result['native_tests_run'],2)
            self.assertEqual(sandbox.run.call_args_list[0].args[0][:3],['python','-B','-c'])
            self.assertEqual(domain.evaluate_code(ROOT,dest,case,case['stub'],sandbox,self.native),result)
            with self.assertRaises(ValueError):domain.evaluate_code(ROOT,dest,case,'changed',sandbox,self.native)
    def test_missing_dependency_fails_before_candidate_files(self):
        sandbox=Mock(image='sha256:fixture');sandbox.run.side_effect=RuntimeError('no jwt')
        with tempfile.TemporaryDirectory() as tmp:
            dest=Path(tmp);case=domain.cases(self.native,'clean')[0]
            with self.assertRaises(RuntimeError):domain.evaluate_code(ROOT,dest,case,case['stub'],sandbox,self.native)
            self.assertFalse((dest/'unit').exists());sandbox.run_process.assert_not_called()

    def test_missing_test_count_is_infrastructure_failure(self):
        sandbox=Mock(image='sha256:fixture')
        sandbox.run.side_effect=['',json.dumps({'verdict':'unclear','reason':'stub'})]
        sandbox.run_process.return_value=CompletedProcess([],1,'','ImportError: missing dependency')
        case=domain.cases(self.native,'clean')[0]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError,'expected exactly 2'):
                domain.evaluate_code(ROOT,Path(tmp),case,case['stub'],sandbox,self.native)
            self.assertFalse((Path(tmp)/'evaluation.json').exists())
