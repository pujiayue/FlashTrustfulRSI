import ast,json,sys,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from flashtrustfulrsi import dual_runtime as d

class DualRuntimeTests(unittest.TestCase):
 def setUp(self):self.config=d.configuration('sha256:'+'1'*64,'sha256:'+'2'*64)
 def test_fixed_controller_and_real_full_task_environment(self):
  plan=d.plan(self.config)
  self.assertEqual(plan['controller_argv'],['/usr/local/bin/python','-B','/workspace/entry.py'])
  self.assertTrue(plan['task_environment']['PATH'].startswith('/opt/miniconda3/envs/testbed/bin:'))
  self.assertEqual(plan['task_environment']['PYTHONPATH'],'/tmp/task/src')
  self.assertEqual(plan['task_environment']['PYTEST_ADDOPTS'],'')
  self.assertIn('COPY --from=task_donor /opt/miniconda3/envs/testbed/ /opt/miniconda3/envs/testbed/',plan['dockerfile'])
  self.assertNotIn('pip install',plan['dockerfile'])
  self.assertFalse(plan['runtime_verified'])
 def test_nonimmutable_or_changed_contract_rejected(self):
  for key,value in [('donor_image','latest'),('controller_python','python'),('task_python','/usr/bin/python'),
                    ('task_source','/testbed/src'),('pytest_report_all','true')]:
   config={**self.config,key:value}
   with self.assertRaises(ValueError):d.plan(config)
  with self.assertRaises(ValueError):d.plan({**self.config,'extra':'ignored?'})
 def test_output_compatibility_is_explicit(self):
  config={**self.config,'pytest_report_all':True}
  self.assertEqual(d.task_environment(config)['PYTEST_ADDOPTS'],'-rA')
  self.assertIn('final patches',' '.join(d.plan(config)['limits']))
 def test_task_checker_enforces_origin_and_real_versions(self):
  with patch.dict(sys.modules,{'dual_runtime':d}):
   from flashtrustfulrsi import dual_runtime_preflight as p
  ast.parse(p.TASK_CHECK)
  for expected in ("source in origin.parents","'8.3.5'","'3.20.1'","'2025.2'","sys.version_info[:2]==(3,9)"):
   self.assertIn(expected,p.TASK_CHECK)
 def test_wrong_controller_fails_before_any_subprocess(self):
  with patch.dict(sys.modules,{'dual_runtime':d}):
   from flashtrustfulrsi import dual_runtime_preflight as p
  with patch.object(p.sys,'version_info',(3,9,21)),patch.object(p.subprocess,'run') as run:
   with self.assertRaisesRegex(RuntimeError,'Controller'):p.activate(self.config)
   run.assert_not_called()
 def test_default_loop_launch_unchanged(self):
  source=(Path(__file__).resolve().parents[1]/'src/flashtrustfulrsi/dgm_swe_loop.py').read_text()
  self.assertIn('runtime_config=None',source)
  self.assertIn("else ['python','-B','/workspace/entry.py']",source)
  self.assertNotIn("add_argument('--dual-runtime'",source)

 def test_meta_edit_and_base_image_refused_before_launch(self):
  from flashtrustfulrsi.dgm_swe_loop import run_agent
  for request,image in [({'self_improve':True},'sha256:'+'3'*64),
                        ({'self_improve':False},self.config['controller_image'])]:
   with self.assertRaises(ValueError):
    run_agent(None,None,request,image,None,None,'unused',runtime_config=self.config)
