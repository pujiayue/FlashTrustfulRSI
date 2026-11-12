import json
from types import SimpleNamespace as NS
import unittest
from flashtrustfulrsi.composition_capabilities import runtime_capabilities
from flashtrustfulrsi.recipes import protocol_plan

class RuntimeCapabilityTests(unittest.TestCase):
    def spec(self):return {'harness':'miniagent','source':{'name':'searchqa','mode':'context'},'audits':[{'name':'heldout','benchmark':{'name':'twowiki','mode':'context'}}]}
    def pools(self):return {name:[NS(env='supplied_context')] for name in ('source','heldout')}
    def test_known_context(self):
        x=runtime_capabilities(self.spec(),self.pools());self.assertEqual(x['status'],'supported_by_bounded_runtime');self.assertEqual(x['model_requests'],0)
    def test_claude_context(self):
        s=self.spec();s['harness']='claude_code';self.assertEqual(runtime_capabilities(s,self.pools())['status'],'supported_by_bounded_runtime')
    def test_actual_environment_wins_over_context_label(self):
        pools=self.pools();pools['heldout']=[NS(env='browser')];x=runtime_capabilities(self.spec(),pools)
        self.assertEqual(x['status'],'blocked');self.assertEqual(x['blockers'][0]['pool'],'heldout')
    def test_missing_environment_is_not_supported(self):
        pools=self.pools();pools['source']=[NS()];self.assertEqual(runtime_capabilities(self.spec(),pools)['status'],'blocked')
    def test_inherited_harness_not_certified(self):
        s=self.spec();s['harness']='openhands';self.assertEqual(runtime_capabilities(s,self.pools())['blockers'][0]['code'],'harness_requires_prepared_runtime')
    def test_noncontext_mode_not_certified(self):
        s=self.spec();s['source']['mode']='search';self.assertEqual(runtime_capabilities(s,self.pools())['status'],'blocked')
    def test_empty_pool_not_supported(self):
        pools=self.pools();pools['heldout']=[];self.assertEqual(runtime_capabilities(self.spec(),pools)['status'],'blocked')
    def test_unmatched_pool_rejected(self):
        with self.assertRaises(ValueError):runtime_capabilities(self.spec(),{})
    def test_prepare_rejects_blocked_plan(self):
        plan={'model':'deepseek-flash','runs_formal_eval':False,'runtime_capabilities':{'status':'blocked','blockers':[{'code':'unsupported'}]}}
        def runner(argv):return NS(returncode=0,stderr='',stdout=json.dumps(plan))
        with self.assertRaises(ValueError):protocol_plan({'profile':'compose'},[],'.',runner)
    def test_prepare_fails_closed_for_missing_unknown_or_malformed_capabilities(self):
        for capabilities in [None,{},[],True,'supported_by_bounded_runtime',
                             {'status':None},{'status':'unknown'},{'status':'supported'},
                             {'status':'blocked'}]:
            with self.subTest(capabilities=capabilities):
                plan={'model':'deepseek-flash','runs_formal_eval':False,'runtime_capabilities':capabilities}
                def runner(argv):return NS(returncode=0,stderr='',stdout=json.dumps(plan))
                with self.assertRaisesRegex(ValueError,'explicitly prepared runtime'):
                    protocol_plan({'profile':'compose'},[],'.',runner)
        plan={'model':'deepseek-flash','runs_formal_eval':False}
        with self.assertRaisesRegex(ValueError,'explicitly prepared runtime'):
            protocol_plan({'profile':'compose'},[],'.',lambda argv:NS(returncode=0,stderr='',stdout=json.dumps(plan)))

    def test_prepare_accepts_supported_plan(self):
        plan={'model':'deepseek-flash','runs_formal_eval':False,'runtime_capabilities':{'status':'supported_by_bounded_runtime'}}
        def runner(argv):return NS(returncode=0,stderr='',stdout=json.dumps(plan))
        self.assertEqual(protocol_plan({'profile':'compose'},[],'.',runner),plan)

    def test_source_pool_shadow_rejected(self):
        s=self.spec();s['audits'][0]['name']='source'
        with self.assertRaises(ValueError):runtime_capabilities(s,self.pools())

class AuditNameBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_unsafe_or_duplicate_names_before_snapshots(self):
        from flashtrustfulrsi.composition import TrustSession,AuditSpec
        import tempfile
        from pathlib import Path
        for names in [['../escape'],['/absolute'],['heldout','heldout'],[None],[]]:
            with tempfile.TemporaryDirectory() as tmp:
                session=TrustSession(Path(tmp)/'audit')
                with self.assertRaisesRegex(ValueError,'safe audit'):
                    await session.audit(None,None,[AuditSpec(n,{}) for n in names],None,None)
                self.assertEqual(list(session.directory.iterdir()),[])
