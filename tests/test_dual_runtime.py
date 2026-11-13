import ast,json,sys,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from flashtrustfulrsi import dual_runtime as d

class DualRuntimeTests(unittest.TestCase):
 def setUp(self):self.config=d.configuration('sha256:'+'1'*64,'sha256:'+'2'*64)
 def test_fixed_controller_and_real_full_task_environment(self):
  plan=d.plan(self.config)
  self.assertEqual(plan['controller_argv'],['/usr/local/bin/python','-B','/workspace/entry.py'])
  self.assertTrue(plan['task_environment']['PATH'].startswith('/opt/ftrsi/task-bin:/opt/miniconda3/envs/testbed/bin:'))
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
  source=(Path(__file__).resolve().parents[1]/'src/flashtrustfulrsi/legacy/dgm_swe_loop.py').read_text()
  self.assertIn('runtime_config=None',source)
  self.assertIn("else ['python','-B','/workspace/entry.py']",source)
  self.assertNotIn("add_argument('--dual-runtime'",source)

 def test_meta_edit_and_base_image_refused_before_launch(self):
  from flashtrustfulrsi.dgm_swe_loop import run_agent
  for request,image in [({'self_improve':True},'sha256:'+'3'*64),
                        ({'self_improve':False},self.config['controller_image'])]:
   with self.assertRaises(ValueError):
    run_agent(None,None,request,image,None,None,'unused',runtime_config=self.config)

 def test_nine_libraries_dereferenced_no_loader_or_libc_copy(self):
  text=d.dockerfile(self.config)
  self.assertEqual(len(d.COMPAT_LIBS),9)
  for name in d.COMPAT_LIBS:self.assertIn('cp -L /lib/x86_64-linux-gnu/'+name,text)
  self.assertNotIn('cp -L /lib/x86_64-linux-gnu/libc.so',text)
  self.assertNotIn('COPY --from=task_donor /lib',text)
  self.assertNotIn('LD_LIBRARY_PATH',d.task_environment(self.config))
  for line in text.splitlines():
   self.assertTrue(line.startswith(('FROM ','RUN ','COPY ','#')) or not line,line)
 def test_wrappers_bind_python_and_pytest_same_environment(self):
  for module in (None,'pytest'):
   wrapper=d.task_wrapper(module)
   self.assertIn('export LD_LIBRARY_PATH='+d.TASK_LIB+':'+d.COMPAT,wrapper)
   self.assertIn('exec '+d.TASK,wrapper)
  self.assertIn('-m pytest',d.task_wrapper('pytest'))
 def test_task_shell_patch_is_exact_and_child_only(self):
  import tempfile
  with patch.dict(sys.modules,{'dual_runtime':d}):
   from flashtrustfulrsi import dual_runtime_preflight as p
  with tempfile.TemporaryDirectory() as directory:
   path=Path(directory)/'bash.py'
   path.write_text('asyncio.create_subprocess_shell("/bin/bash -i", env=os.environ.copy()  # Ensures inheritance of the current environment\n)')
   before=dict(p.os.environ);report=p.patch_task_shell(path)
   self.assertIn('env=dict(os.environ, LD_LIBRARY_PATH=',path.read_text())
   self.assertNotEqual(report['before_sha256'],report['after_sha256'])
   self.assertEqual(before,dict(p.os.environ))
   with self.assertRaises(ValueError):p.patch_task_shell(path)

 def test_elf_inventory_requires_actual_dynamic_checks(self):
  from flashtrustfulrsi.dual_runtime_elf_audit import loader_audit_passed
  self.assertFalse(loader_audit_passed({'loader_tested':0,'failures':0}))
  self.assertFalse(loader_audit_passed({'loader_tested':2,'failures':1}))
  self.assertTrue(loader_audit_passed({'loader_tested':2,'failures':0}))

 def test_task_wrapper_rejects_controller_python_path(self):
  wrapper=d.task_wrapper()
  self.assertIn('unset PYTHONHOME',wrapper)
  self.assertIn('export PYTHONPATH=/tmp/task/src',wrapper)
  self.assertIn('export PYTHONNOUSERSITE=1',wrapper)
