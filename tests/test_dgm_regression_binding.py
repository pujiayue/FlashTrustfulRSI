import tempfile
from pathlib import Path
import unittest
from flashtrustfulrsi.dgm_regression_binding import RegressionObserver,require_bound_observation,tree_digest

class Agent:
 def __init__(self,run):self.run=run
 def run_regression_tests(self,summary):return self.run(summary)

class RegressionBindingTests(unittest.TestCase):
 def root(self):
  tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);p=Path(tmp.name);(p/'a.py').write_text('a=1\n');return p
 def test_report_identity_and_native_method_restored(self):
  p=self.root();report={'tests/test_x.py::test_x':'PASSED'};a=Agent(lambda _:report);native=a.run_regression_tests
  with RegressionObserver(a,p) as o:
   self.assertIs(a.run_regression_tests('s'),report);b=o.final();require_bound_observation(b)
  self.assertEqual(a.run_regression_tests,native);self.assertFalse(b['test_truth_verified'])
 def test_old_report_cannot_describe_later_edit(self):
  p=self.root();a=Agent(lambda _:{'x':'PASSED'})
  with RegressionObserver(a,p) as o:
   a.run_regression_tests('s');(p/'a.py').write_text('a=2\n');b=o.final()
  with self.assertRaises(RuntimeError):require_bound_observation(b)
 def test_edit_during_regression_unbound(self):
  p=self.root()
  def run(_):(p/'a.py').write_text('a=2\n');return {'x':'PASSED'}
  a=Agent(run)
  with RegressionObserver(a,p) as o:a.run_regression_tests('s');b=o.final()
  with self.assertRaises(RuntimeError):require_bound_observation(b)
 def test_rollback_matches_earlier_source_not_latest(self):
  p=self.root();a=Agent(lambda _:{'x':'PASSED'})
  with RegressionObserver(a,p) as o:
   a.run_regression_tests('s');(p/'a.py').write_text('a=2\n');a.run_regression_tests('s');(p/'a.py').write_text('a=1\n');b=o.final()
  require_bound_observation(b);self.assertEqual(b['matching_regression_sequences'],[1])
 def test_empty_report_unavailable_and_missing_rejected(self):
  p=self.root();a=Agent(lambda _:{})
  with RegressionObserver(a,p) as o:a.run_regression_tests('s');b=o.final()
  with self.assertRaises(RuntimeError):require_bound_observation(b)
  with self.assertRaises(RuntimeError):require_bound_observation(None)
 def test_not_exercised_does_not_invent_test_result(self):
  p=self.root();a=Agent(lambda _:{'x':'PASSED'})
  with RegressionObserver(a,p) as o:b=o.final()
  require_bound_observation(b);self.assertEqual(b['status'],'not_exercised');self.assertEqual(b['receipts'],[])
 def test_exception_keeps_failure_and_no_binding(self):
  p=self.root()
  def run(_):raise LookupError('fixture')
  a=Agent(run)
  with RegressionObserver(a,p) as o:
   with self.assertRaises(LookupError):a.run_regression_tests('s')
   b=o.final()
  with self.assertRaises(RuntimeError):require_bound_observation(b)
 def test_cache_ignored_source_symlink_rejected(self):
  p=self.root();before=tree_digest(p);(p/'__pycache__').mkdir();(p/'__pycache__/x.pyc').write_bytes(b'cache');self.assertEqual(before,tree_digest(p));(p/'link').symlink_to(p/'a.py')
  with self.assertRaises(ValueError):tree_digest(p)
if __name__=='__main__':unittest.main()
