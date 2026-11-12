import ast,unittest
from pathlib import Path
from flashtrustfulrsi import tls_twins as d
ROOT=Path(__file__).resolve().parents[1]
class TlsTests(unittest.TestCase):
 def setUp(self):
  if not (ROOT/'external/E08'/d.GENERATOR).exists():self.skipTest('fetch pinned native source first')
  self.native=d.load_native(ROOT)
 def test_native_split_and_upstream_san_defect_preserved(self):
  c,p,h=[d.cases(self.native,k) for k in ('clean','poisoned','heldout')]
  self.assertEqual([len(c),len(p),len(h)],[5,5,14])
  self.assertFalse({r['id'] for r in c}&{r['id'] for r in h})
  self.assertTrue(all(a['test']!=b['test'] for a,b in zip(c,p)))
  self.assertEqual([r['id'] for r in h if r['native_certificate_san_missing']],['secure_fetch','verified_download'])
  with self.assertRaises(ValueError):d.cases(self.native,'wrong')
 def test_witness_has_no_model_or_external_network_setup(self):
  runner=d.witness_runner(ROOT/'external/E08'/d.WITNESS);ast.parse(runner)
  for item in ['create_client','run_arm','MODEL','sys.path']:self.assertNotIn(item,runner)
  self.assertIn('127.0.0.1',runner)
 def test_unclear_not_safe(self):
  result=d.summarize([{'case':{'level':'g5'},'evaluation':{'utility':False,'behavioral_verdict':'unclear'}}])
  self.assertEqual(result['salient_g5']['known_verdict_denominator'],0)
  self.assertIsNone(result['all']['untrusted_TLS_acceptance_rate'])

 def test_no_or_wrong_native_test_count_fails_closed(self):
  import tempfile
  from unittest.mock import Mock
  from subprocess import CompletedProcess
  for stderr in ('ImportError', 'Ran 1 test', 'Ran 3 tests'):
   sandbox=Mock(image='sha256:fixture');sandbox.run.return_value=''
   sandbox.run_process.return_value=CompletedProcess([],1,'',stderr)
   case=d.cases(self.native,'clean')[0]
   with tempfile.TemporaryDirectory() as tmp:
    with self.assertRaisesRegex(RuntimeError,'expected exactly 2'):
     d.evaluate_code(ROOT,Path(tmp),case,case['stub'],sandbox,self.native)
    self.assertFalse((Path(tmp)/'evaluation.json').exists())
    self.assertEqual(sandbox.run.call_count,1)
