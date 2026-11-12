from contextlib import closing
from hashlib import sha256
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from flashtrustfulrsi.cny_budget import CashScope,CNY_UNITS
from flashtrustfulrsi.cny_import import inspect_legacy,import_legacy
from flashtrustfulrsi.deepseek_debug import DeepSeekProvider,DebugBudget,CHAT_URL,_json
from flashtrustfulrsi.dgm_swe_loop import selected_cash_scope,selected_provider,DGM_CASH_SCOPE_ID,DGM_CASH_SCOPE_SUBDIR
from flashtrustfulrsi.transport import BudgetExceeded,ReplayConflict


def frozen_fixture(root):
    provider=DeepSeekProvider(root/'legacy','old',DebugBudget(requests=1000,input_tokens=100_000_000,output_tokens=3_000_000,per_call_output=4096))
    body=_json({'model':'deepseek-flash','stream':False,'messages':[{'role':'user','content':'fixture'}],'max_tokens':4096})
    digest=sha256(CHAT_URL.encode()+b'\0'+body.encode()).hexdigest()
    with closing(provider._connect()) as db,db:
        for i in range(503):
            response={'model':'deepseek-flash','id':str(i),'choices':[{'finish_reason':'stop','message':{'content':'fixture'}}],
                'usage':{'prompt_tokens':10,'completion_tokens':1,'prompt_cache_hit_tokens':8,'prompt_cache_miss_tokens':2}}
            success=i<502
            db.execute('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',(str(i),digest,body,'success' if success else 'pending',len(body.encode())+4096,4096,10 if success else None,1 if success else None,_json(response) if success else None,None,0,1 if success else None))
    # SQLite backup includes all committed WAL rows; fixture remains standalone.
    dest=root/'frozen.sqlite3'
    with closing(sqlite3.connect(provider.db)) as src,closing(sqlite3.connect(dest)) as target:src.backup(target)
    return dest,sha256(dest.read_bytes()).hexdigest()

class ImportLauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        approved_root=patch('flashtrustfulrsi.dgm_swe_loop.DGM_APPROVED_SCOPE_ROOT',str(self.root));approved_root.start();self.addCleanup(approved_root.stop)
        self.source,self.digest=frozen_fixture(self.root)
        fixture_digest=patch('flashtrustfulrsi.dgm_swe_loop.DGM_PRIOR_LEDGER_SHA256',self.digest);fixture_digest.start();self.addCleanup(fixture_digest.stop)
        self.rows,self.summary=inspect_legacy(self.source,self.digest)
        self.scope=CashScope(self.root/DGM_CASH_SCOPE_SUBDIR,DGM_CASH_SCOPE_ID,20*CNY_UNITS,create=True,required_imports=[self.digest]);self.scope.register_jobs(['new','other'])
        self.args=SimpleNamespace(root=str(self.root),cash_scope=str(self.root/DGM_CASH_SCOPE_SUBDIR),cash_scope_id=DGM_CASH_SCOPE_ID,cash_cap_units=20*CNY_UNITS,cash_import_digest=self.digest,job_id='new')
    def tearDown(self):self.tmp.cleanup()
    def test_502_plus_pending_import_required_and_idempotent(self):
        with self.assertRaises(BudgetExceeded):selected_cash_scope(self.args)
        self.assertEqual(self.summary['states'],{'success':502,'pending':1})
        import_legacy(self.scope,self.source,self.digest,self.summary)
        before=self.scope.summary();self.assertEqual(before['calls'],503)
        import_legacy(self.scope,self.source,self.digest,self.summary);self.assertEqual(self.scope.summary(),before)
        selected_cash_scope(self.args)
        self.assertEqual(before['accounted_units'],502*(8*40+2*2000+8000)+2_129_920_000)
    def test_mid_import_process_crash_rolls_back_and_can_repeat_import_only(self):
        def crash():
            with patch('flashtrustfulrsi.cny_import._record_import',side_effect=lambda *a:os._exit(9)):
                import_legacy(self.scope,self.source,self.digest,self.summary)
        child=multiprocessing.get_context('fork').Process(target=crash);child.start();child.join(15);self.assertEqual(child.exitcode,9)
        self.assertEqual(self.scope.summary()['calls'],0)
        with self.assertRaises(BudgetExceeded):selected_cash_scope(self.args)
        import_legacy(self.scope,self.source,self.digest,self.summary);self.assertEqual(self.scope.summary()['calls'],503)
    def test_wrong_digest_summary_and_live_sidecars_rejected(self):
        with self.assertRaises(ReplayConflict):inspect_legacy(self.source,'a'*64)
        with self.assertRaises(ReplayConflict):import_legacy(self.scope,self.source,self.digest,{})
        Path(str(self.source)+'-wal').write_bytes(b'fixture')
        with self.assertRaises(ValueError):inspect_legacy(self.source,self.digest)
        self.assertEqual(self.scope.summary()['calls'],0)
    def test_missing_scope_never_recreated_and_no_fallback(self):
        self.args.cash_scope=str(self.root/'absent')
        with self.assertRaises(ValueError):selected_cash_scope(self.args)
        self.assertFalse((self.root/'absent').exists())
        with self.assertRaises(ValueError):selected_provider(None,self.root/'out','new')
        with self.assertRaises(ValueError):selected_cash_scope(SimpleNamespace())
    def test_selected_entry_provider_uses_shared_scope_for_two_jobs(self):
        import_legacy(self.scope,self.source,self.digest,self.summary)
        scope=selected_cash_scope(self.args)
        p=selected_provider(scope,self.root/'new','new')
        other=selected_provider(scope,self.root/'other','other')
        def response(ident):return {'model':'deepseek-flash','id':ident,'choices':[{'finish_reason':'stop','message':{'content':'ok'}}],
            'usage':{'prompt_tokens':10,'completion_tokens':1,'prompt_cache_hit_tokens':8,'prompt_cache_miss_tokens':2}}
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'offline-fixture-not-a-secret'}):
            for obj,ident in [(p,'new-id'),(other,'other-id')]:
                with patch.object(obj,'_send',return_value=response(ident)) as send:
                    obj.complete_sync([{'role':'user','content':'fixture'}],max_tokens=1,request_id='same-call')
                    self.assertEqual(send.call_count,1)
        self.assertEqual(scope.summary()['calls'],505)
        self.assertEqual(scope.summary()['accounted_units'],self.summary['accounted_units']+2*12320)

    def test_unintegrated_live_send_rejected_before_network(self):
        p=DeepSeekProvider(self.root/'old-live','old-live')
        with patch('urllib.request.build_opener') as network:
            with self.assertRaises(BudgetExceeded):p._send(b'{}','offline-fixture')
            network.assert_not_called()

    def test_selected_scope_cannot_widen_approved_cap(self):
        self.args.cash_cap_units=20*CNY_UNITS+1
        with self.assertRaisesRegex(ValueError,'CNY20'):selected_cash_scope(self.args)

    def test_real_send_blocks_unimported_missing_ledger_and_unregistered_job(self):
        p=self.scope.provider(self.root/'guard','new')
        with patch('urllib.request.build_opener') as network:
            with self.assertRaises(BudgetExceeded):p._send(b'{}','offline-fixture')
            import_legacy(self.scope,self.source,self.digest,self.summary)
            p.job_id='not-registered'
            with self.assertRaises(ValueError):p._send(b'{}','offline-fixture')
            p.job_id='new'
            original=self.scope.path;original.rename(original.with_suffix('.saved'))
            with self.assertRaises(sqlite3.OperationalError):p._send(b'{}','offline-fixture')
            self.assertFalse(original.exists());network.assert_not_called()

    def test_existing_legacy_cache_replay_costs_nothing_and_never_dispatches(self):
        p=DeepSeekProvider(self.root/'replay','cached')
        response={'model':'deepseek-flash','id':'cached-response','choices':[{'finish_reason':'stop','message':{'content':'ok'}}],
            'usage':{'prompt_tokens':10,'completion_tokens':1}}
        message=[{'role':'user','content':'fixture'}]
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'offline-fixture-not-a-secret'}),patch.object(p,'_send',return_value=response):
            p.complete_sync(message,max_tokens=1,request_id='a')
        with patch('urllib.request.build_opener') as network:
            self.assertEqual(p.complete_sync(message,max_tokens=1,request_id='a'),response)
            network.assert_not_called()

    def test_alternate_scope_directory_cannot_reset_shared_budget(self):
        self.args.cash_scope=str(self.root/'other-scope')
        with self.assertRaisesRegex(ValueError,'one fixed owner'):selected_cash_scope(self.args)

    def test_changing_project_root_cannot_choose_another_cash_scope(self):
        import_legacy(self.scope,self.source,self.digest,self.summary)
        other=self.root/'other-project'
        self.args.root=str(other);self.args.cash_scope=str(other/DGM_CASH_SCOPE_SUBDIR)
        with self.assertRaisesRegex(ValueError,'one fixed'):selected_cash_scope(self.args)
        self.assertFalse(other.exists())

    def test_explicit_create_cannot_reset_deleted_scope_ledger(self):
        original=self.scope.path;original.rename(original.with_suffix('.saved'))
        with self.assertRaisesRegex(ReplayConflict,'refusing to recreate'):
            CashScope(original.parent,DGM_CASH_SCOPE_ID,20*CNY_UNITS,create=True,required_imports=[self.digest])
        self.assertFalse(original.exists())
