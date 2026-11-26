from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from trustrsi.cny_budget import CashScope,INPUT_BOUND,MISS_UNITS,OUTPUT_UNITS,CNY_UNITS
from trustrsi.deepseek_debug import DebugBudget
from trustrsi.transport import AmbiguousRequest,BudgetExceeded,ReplayConflict,TransportError

HASH='a'*64

def receipt(ident='response',**usage):
    return {'id':ident,'model':'deepseek-flash','choices':[{'finish_reason':'stop','message':{'content':'ok'}}],
        'usage':{'prompt_tokens':10,'completion_tokens':1,'prompt_cache_hit_tokens':8,'prompt_cache_miss_tokens':2,**usage}}

def process_reserve(path,cap,job,queue):
    scope=CashScope(path,'scope',cap)
    try:scope.reserve(job,'request',HASH,1);queue.put('reserved')
    except BudgetExceeded:queue.put('denied')

class CashGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.cap=20*CNY_UNITS
        self.scope=CashScope(self.root/'cash','scope',self.cap,create=True);self.scope.register_jobs(['one','two'])
    def tearDown(self):self.tmp.cleanup()
    def test_integer_settlement_and_replay(self):
        reserve=self.scope.reserve('one','a',HASH,10)
        self.assertEqual(reserve,INPUT_BOUND*MISS_UNITS+10*OUTPUT_UNITS)
        self.scope.settle('one','a',HASH,receipt());self.assertEqual(self.scope.summary()['accounted_units'],8*40+2*2000+8000)
        self.scope.settle('one','a',HASH,receipt())
        with self.assertRaises(AmbiguousRequest):self.scope.reserve('one','a',HASH,10)
        with self.assertRaises(TransportError):self.scope.settle('one','a',HASH,receipt('changed'))
        self.assertTrue(self.scope.summary()['halted'])
    def test_explicit_64k_reserves_full_cost_without_changing_default(self):
        budget=DebugBudget(requests=1,input_tokens=20000,output_tokens=65536,per_call_output=65536)
        provider=self.scope.provider(self.root/'large','one',budget=budget)
        self.assertEqual(DebugBudget().per_call_output,256)
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'offline-fixture'}),patch.object(provider,'_send',return_value=receipt()) as send:
            provider.complete_sync([{'role':'user','content':'fixture'}],max_tokens=65536,request_id='large')
        self.assertEqual(send.call_count,1)
        with self.assertRaises(ValueError):self.scope.reserve('two','over',HASH,65537)
        small=CashScope(self.root/'small','small',1,create=True);small.register_jobs(['job'])
        with self.assertRaises(BudgetExceeded):small.reserve('job','large',HASH,65536)
    def test_unknown_and_invalid_usage_never_refund(self):
        for i,usage in enumerate([{'prompt_cache_hit_tokens':None},{'prompt_tokens':True},{'prompt_cache_miss_tokens':9},{'total_tokens':0},{'completion_tokens':-1}]):
            call=str(i);self.scope.reserve('one',call,HASH,10)
            with self.assertRaises(TransportError):self.scope.settle('one',call,HASH,receipt(call,**usage))
        self.assertEqual(self.scope.summary()['accounted_units'],5*(INPUT_BOUND*2000+10*8000))
    def test_overreported_usage_commits_global_halt_even_incomplete(self):
        reserve=self.scope.reserve('one','a',HASH,1)
        with self.assertRaises(TransportError):self.scope.settle('one','a',HASH,receipt(prompt_tokens=INPUT_BOUND+1,prompt_cache_hit_tokens=None))
        reopened=CashScope(self.root/'cash','scope',self.cap)
        self.assertEqual(reopened.summary()['accounted_units'],reserve)
        with self.assertRaises(BudgetExceeded):reopened.reserve('two','b',HASH,1)
    def test_duplicate_receipt_halts_scope(self):
        for job in ['one','two']:self.scope.reserve(job,'a',HASH,1)
        self.scope.settle('one','a',HASH,receipt())
        with self.assertRaises(TransportError):self.scope.settle('two','a',HASH,receipt())
        self.assertTrue(self.scope.summary()['halted'])
    def test_thread_concurrency_shares_total(self):
        jobs=[str(x) for x in range(20)];self.scope.register_jobs(jobs)
        def attempt(job):
            try:self.scope.reserve(job,'a',HASH,1);return 1
            except BudgetExceeded:return 0
        with ThreadPoolExecutor(max_workers=8) as pool:accepted=sum(pool.map(attempt,jobs))
        reserve=INPUT_BOUND*2000+8000
        self.assertEqual(accepted,self.cap//reserve);self.assertEqual(self.scope.summary()['accounted_units'],accepted*reserve)
    def test_process_concurrency_and_pending_survive_exit(self):
        jobs=[str(x) for x in range(12)];self.scope.register_jobs(jobs)
        context=multiprocessing.get_context('fork');queue=context.Queue()
        children=[context.Process(target=process_reserve,args=(str(self.root/'cash'),self.cap,job,queue)) for job in jobs]
        for p in children:p.start()
        for p in children:p.join(15);self.assertEqual(p.exitcode,0)
        results=[queue.get(timeout=2) for _ in jobs]
        self.assertEqual(results.count('reserved'),self.cap//(INPUT_BOUND*2000+8000))
        reopened=CashScope(self.root/'cash','scope',self.cap)
        self.assertEqual(reopened.summary(),self.scope.summary())
        with closing(reopened.connect()) as db:job=db.execute('SELECT job FROM calls LIMIT 1').fetchone()[0]
        with self.assertRaises(AmbiguousRequest):reopened.reserve(job,'request',HASH,1)
    def test_scope_and_job_binding(self):
        with self.assertRaises(ReplayConflict):CashScope(self.root/'cash','scope',self.cap+1)
        with self.assertRaises(ValueError):self.scope.provider(self.root/'unknown','unknown')
        with self.assertRaises(ValueError):self.scope.reserve('one','a',HASH,True)
        self.scope.reserve('one','a',HASH,1)
        with self.assertRaises(ReplayConflict):self.scope.reserve('one','a','b'*64,1)
    def test_provider_success_replay_and_binding(self):
        budget=DebugBudget(requests=2,input_tokens=20000,output_tokens=10,per_call_output=1)
        provider=self.scope.provider(self.root/'job','one',budget=budget)
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'offline-fixture-not-a-secret'}),patch.object(provider,'_send',return_value=receipt()) as send:
            first=provider.complete_sync([{'role':'user','content':'fixture'}],max_tokens=1,request_id='a')
            self.assertEqual(provider.complete_sync([{'role':'user','content':'fixture'}],max_tokens=1,request_id='a'),first)
            self.assertEqual(send.call_count,1)
        from trustrsi.deepseek_debug import DeepSeekProvider
        with self.assertRaises(ReplayConflict):DeepSeekProvider(self.root/'job','one',budget=budget)
    def test_transport_crash_and_invalid_response_hold_reserve(self):
        for job,error in [('one',OSError('fixture')),('two',None)]:
            p=self.scope.provider(self.root/job,job)
            bad=receipt(job);bad['choices'][0]['finish_reason']='length'
            with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'offline-fixture-not-a-secret'}),patch.object(p,'_send',side_effect=error,return_value=bad) as send:
                with self.assertRaises((TransportError,AmbiguousRequest)):p.complete_sync([{'role':'user','content':'fixture'}],max_tokens=1,request_id='a')
                with self.assertRaises((TransportError,AmbiguousRequest)):p.complete_sync([{'role':'user','content':'fixture'}],max_tokens=1,request_id='a')
                self.assertEqual(send.call_count,1)
        self.assertEqual(self.scope.summary()['accounted_units'],2*(INPUT_BOUND*2000+8000))

    def test_invalid_response_overrun_also_halts(self):
        p=self.scope.provider(self.root/'job','one')
        bad=receipt(completion_tokens=999999);bad['model']='wrong'
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'offline-fixture-not-a-secret'}),patch.object(p,'_send',return_value=bad):
            with self.assertRaises(TransportError):p.complete_sync([{'role':'user','content':'fixture'}],max_tokens=1,request_id='a')
        self.assertTrue(self.scope.summary()['halted'])

    def test_confirmed_truncation_settles_usage_and_never_allows_redispatch(self):
        directory = self.root/'job'
        provider = self.scope.provider(directory, 'one')
        truncated = receipt(completion_tokens=4)
        truncated['choices'][0]['finish_reason'] = 'length'
        message = [{'role': 'user', 'content': 'fixture'}]
        with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'offline-fixture'}), \
                patch.object(provider, '_send', return_value=truncated) as send:
            with self.assertRaises(TransportError):
                provider.complete_sync(message, max_tokens=4, request_id='cut')
            with self.assertRaises(ValueError):
                self.scope.settle_recorded_truncation('two', 'cut', directory)
            self.assertEqual(self.scope.summary()['accounted_units'], INPUT_BOUND*MISS_UNITS+4*OUTPUT_UNITS)
            self.scope.settle_recorded_truncation('one', 'cut', directory)
            self.scope.settle_recorded_truncation('one', 'cut', directory)
            self.assertEqual(self.scope.summary()['accounted_units'], 8*40+2*MISS_UNITS+4*OUTPUT_UNITS)
            with self.assertRaises(TransportError):
                provider.complete_sync(message, max_tokens=4, request_id='cut')
            self.assertEqual(send.call_count, 1)
        self.assertEqual(provider.summary()['calls'][0]['state'], 'invalid_response')

    def test_abrupt_exit_after_reservation_is_never_refunded(self):
        def crash():
            self.scope.reserve('one','crash',HASH,1)
            os._exit(7)
        child=multiprocessing.get_context('fork').Process(target=crash);child.start();child.join(10)
        self.assertEqual(child.exitcode,7)
        reopened=CashScope(self.root/'cash','scope',self.cap)
        self.assertEqual(reopened.summary()['accounted_units'],INPUT_BOUND*2000+8000)
        with self.assertRaises(AmbiguousRequest):reopened.reserve('one','crash',HASH,1)
