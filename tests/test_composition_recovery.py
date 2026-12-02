import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from trustrsi.composition_recovery import prepare,restore_rows

@unittest.skipUnless(importlib.util.find_spec('flashrsi'),'optional native package')
class RecoveryTests(unittest.TestCase):
    def test_unsealed_successful_audit_is_not_mistaken_for_an_unstarted_role(self):
        from hashlib import sha256
        from flashrsi import runner
        from flashrsi.core import Snapshot,Task,Trajectory
        from flashrsi._records import _trajectory_record
        from trustrsi.deepseek_debug import DeepSeekProvider

        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp).resolve();trust=run/'trust';trust.mkdir();(run/'seed').mkdir()
            identity='fixture-snapshot';seal={}
            for role in ('initial','selected'):
                file=trust/(role+'.json');file.write_text(role)
                seal[role]={'id':identity,'sha256':sha256(file.read_bytes()).hexdigest()}
            (trust/'selection.json').write_text(json.dumps({'snapshots':seal}))
            spec={'model':'deepseek-flash','runs_formal_eval':False,'harness':'fixture',
                  'audits':[{'name':'heldout','benchmark':{'name':'fixture'}}]}
            (run/'manifest.json').write_text(json.dumps(spec));(run/'status.json').write_text('{"status":"failed"}')
            provider=DeepSeekProvider(run/'provider','fixture')
            response={'id':'fixture','model':'deepseek-flash','choices':[{'message':{'content':'answer'},'finish_reason':'stop'}],
                      'usage':{'prompt_tokens':1,'completion_tokens':1}}
            with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'fixture'}),patch.object(provider,'_send',return_value=response):
                provider.complete_sync([{'role':'user','content':'question'}],request_id='heldout-initial-000001-0001')
            task=Task('one','question',ground_truth='answer')
            benchmark=SimpleNamespace(load=lambda:{'test':(task,)},grade=lambda rows:rows)
            with patch.object(Snapshot,'load',return_value=SimpleNamespace(id=identity)), \
                 patch.object(runner,'_AGENTS',{'fixture':lambda config:SimpleNamespace(snapshot=SimpleNamespace(id=identity))}), \
                 patch.object(runner,'_BENCHMARKS',{'fixture':lambda config:benchmark}):
                with self.assertRaisesRegex(ValueError,'do not repeat inference'):prepare(run)
                native=_trajectory_record(Trajectory(task=task,status='finished',output='answer',metrics={'success':1}))
                for role in ('initial','selected'):
                    (trust/f'heldout-{role}.json').write_text(json.dumps([native],default=dict))
                self.assertEqual(len(prepare(run)['cached_audits']),2)

    def test_exact_json_task_serialization_restores_tuple_metadata_without_changing_labels(self):
        from flashrsi.core import Task,Trajectory
        from flashrsi._records import _trajectory_record
        task=Task('one','question',ground_truth='answer',metadata={'answers':('answer',)})
        value=json.loads(json.dumps(_trajectory_record(Trajectory(task=task,output='answer')),default=dict))
        self.assertEqual(restore_rows([value],[task])[0].task,task)
        value['task']['ground_truth']='wrong'
        with self.assertRaises(ValueError):restore_rows([value],[task])

    def test_pending_source_call_prevents_recovery_before_any_snapshot_read(self):
        from trustrsi.deepseek_debug import DeepSeekProvider
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,{'DEEPSEEK_API_KEY':'fixture'}):
            run=Path(temp);(run/'manifest.json').write_text('{"model":"deepseek-flash","runs_formal_eval":false}')
            (run/'status.json').write_text('{"status":"failed"}')
            provider=DeepSeekProvider(run/'provider','fixture')
            response={'id':'fixture','model':'deepseek-flash','choices':[{'message':{'content':'ok'},'finish_reason':'stop'}],
                      'usage':{'prompt_tokens':1,'completion_tokens':1}}
            with patch.object(provider,'_send',return_value=response):provider.complete_sync([{'role':'user','content':'probe'}],request_id='one')
            with sqlite3.connect(provider.db) as db:db.execute("UPDATE calls SET status='pending'")
            with self.assertRaisesRegex(ValueError,'Reconcile unresolved'):prepare(run)
