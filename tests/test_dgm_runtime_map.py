import contextlib,hashlib,io,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch,Mock
from flashtrustfulrsi import dgm_runtime_map as m,dual_runtime as d,dgm_swe_loop as loop

class RuntimeMapTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
  self.controller='sha256:'+'1'*64
  self.scorers={key:'sha256:'+str(i)*64 for i,key in enumerate((loop.TRAIN,*loop.HELDOUT),2)}
  self.bases={key:'base-'+key for key in self.scorers}
  self.doc={'schema':'ftrsi.dgm-runtime-map.v1','tasks':{key:{'config':d.configuration(self.controller,image),
      'derived_image':None,'receipt':None} for key,image in self.scorers.items()}}
  self.path=self.root/'map.json'
 def tearDown(self):self.tmp.cleanup()
 def load(self):
  self.path.write_text(json.dumps(self.doc));return m.load_runtime_map(self.path,self.controller,self.scorers,self.bases)
 def complete(self):
  for i,(ident,row) in enumerate(self.doc['tasks'].items(),5):
   row['derived_image']='sha256:'+str(i)*64;row['receipt']=str(i)+'.json'
   evidence=str(i)+'.txt';(self.root/evidence).write_text('offline test fixture only')
   receipt={'schema':'ftrsi.dual-runtime-receipt.v1','task_id':ident,'derived_image':row['derived_image'],
       'controller_image':self.controller,'donor_image':self.scorers[ident],'config_sha256':m.digest(row['config']),
       'dockerfile_sha256':hashlib.sha256(d.dockerfile(row['config']).encode()).hexdigest(),
       'task_base_sha256':self.bases[ident],'checks':{key:True for key in ('offline_build','sandbox_isolation',
        'controller_python312','task_python39','real_dependencies','candidate_source_origin','pytest_collection','negative_preflight')},
       'evidence_files':{evidence:hashlib.sha256((self.root/evidence).read_bytes()).hexdigest()}}
   (self.root/row['receipt']).write_text(json.dumps(receipt))
 def test_default_no_map(self):
  self.assertIsNone(m.load_runtime_map(None,self.controller,self.scorers,self.bases))
  self.assertEqual(m.task_runtime(None,loop.TRAIN,self.controller),(self.controller,None))
 def test_missing_receipts_block_not_validate_image_string(self):
  self.assertEqual(self.load()['status'],'blocked')
  for i,row in enumerate(self.doc['tasks'].values(),5):row['derived_image']='sha256:'+str(i)*64
  with self.assertRaises(RuntimeError):m.require_ready(self.load())
 def test_missing_extra_wrong_donor_or_controller_rejected(self):
  original=json.loads(json.dumps(self.doc))
  for kind in ('missing','extra','donor','controller'):
   self.doc=json.loads(json.dumps(original))
   if kind=='missing':self.doc['tasks'].pop(loop.TRAIN)
   elif kind=='extra':self.doc['tasks']['unknown']=self.doc['tasks'][loop.TRAIN]
   else:self.doc['tasks'][loop.TRAIN]['config'][kind+'_image']='sha256:'+'9'*64
   with self.assertRaises(ValueError):self.load()
 def test_receipts_and_live_image_check(self):
  self.complete();mapping=self.load();m.require_ready(mapping)
  image,config=m.task_runtime(mapping,loop.TRAIN,self.controller)
  self.assertEqual(config['donor_image'],self.scorers[loop.TRAIN])
  run=Mock(side_effect=[SimpleNamespace(returncode=0,stdout=row['derived_image']+'\n') for row in mapping['tasks'].values()])
  m.check_local_images(mapping,run);self.assertEqual(run.call_count,3)
  with self.assertRaises(RuntimeError):m.check_local_images(mapping,Mock(return_value=SimpleNamespace(returncode=1,stdout='')))
 def test_receipt_tamper_or_false_check_rejected(self):
  self.complete();p=self.root/'5.json';r=json.loads(p.read_text());r['checks']['pytest_collection']=False;p.write_text(json.dumps(r))
  with self.assertRaises(RuntimeError):m.require_ready(self.load())
  r['derived_image']='sha256:'+'9'*64;p.write_text(json.dumps(r))
  with self.assertRaises(ValueError):self.load()
 def test_duplicate_derived_and_escaping_receipt_rejected(self):
  self.complete();rows=list(self.doc['tasks'].values());rows[1]['derived_image']=rows[0]['derived_image']
  with self.assertRaises(ValueError):self.load()
  self.complete();rows[0]['receipt']='../secret'
  with self.assertRaises(ValueError):self.load()
 def test_plan_only_surfaces_block_without_provider(self):
  self.path.write_text(json.dumps(self.doc));data={}
  for ident in self.scorers:
   task=self.root/(ident+'.json');task.write_text(json.dumps({'instance_id':ident,'base_commit':loop.BASES[ident]}))
   base=self.root/(ident+'.tar');base.write_bytes(b'fixture');data[ident]={'task':task,'base':base}
  args=SimpleNamespace(root=str(self.root),score_python=str(self.root.parent/'runtime-deps-20261107/agentbreeder/bin/python'),
      job_id='dev-dsflash-dgm-swe-map-plan',generations=2,image_train=self.scorers[loop.TRAIN],
      image_heldout_1810=self.scorers[loop.HELDOUT[0]],image_heldout_1702=self.scorers[loop.HELDOUT[1]],
      image_agent=self.controller,seed=42,plan_only=True,task_runtime_map=str(self.path))
  with patch.object(loop,'assets',return_value=data),patch.object(loop,'DeepSeekProvider') as provider,contextlib.redirect_stdout(io.StringIO()) as output:
   loop.execute(args)
  result=json.loads(output.getvalue());self.assertEqual(result['task_runtime_map']['status'],'blocked');provider.assert_not_called()
  self.assertEqual(result['images'],self.scorers);self.assertEqual(result['agent_image'],self.controller)
 def test_meta_and_scorer_paths_unchanged(self):
  s=Path(loop.__file__).read_text()
  self.assertIn("'self_improve':True},args.image_agent",s)
  self.assertIn("'--image',image_map[ident]",s)
  self.assertIn('runtime_config=runtime_config',s)
