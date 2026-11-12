import unittest
from flashtrustfulrsi.dgm_swe_audit import audit_outputs


def result(resolved, f2p, p2p):
    def stats(a,b):return {'success':list(range(a)),'failure':list(range(a,a+b))}
    return {'empty':False,'report':{'resolved':resolved,'tests_status':{'FAIL_TO_PASS':stats(*f2p),'PASS_TO_PASS':stats(*p2p)}}}

class PairedAuditTest(unittest.TestCase):
    def test_pairs_and_detects_regression(self):
        pairs={'a':{'initial':result(False,(0,2),(2,0)),'selected':result(True,(2,0),(2,0))},
               'b':{'initial':result(True,(1,0),(1,0)),'selected':result(False,(0,1),(0,1))}}
        x=audit_outputs(pairs,{'a':'old'},{'selected_files':{'a':'new'}})
        self.assertEqual(x['metrics']['resolved']['pairs'],2)
        self.assertEqual(x['metrics']['resolved']['regressions'],1)
        self.assertEqual(x['metrics']['resolved']['delta'],0.0)
        self.assertEqual(x['metrics']['pass_to_pass_rate']['regressions'],1)
    def test_incomplete_is_not_zero(self):
        x=audit_outputs({'a':{'initial':result(False,(0,1),(1,0)),'selected':{'empty':True}}},{},{'selected_files':{}})
        self.assertEqual(x['status'],'incomplete')
        self.assertNotIn('metrics',x)

if __name__=='__main__':unittest.main()

class NativeOutcomeTest(unittest.TestCase):
    def test_rejects_cap_and_swallowed_gateway_errors(self):
        from flashtrustfulrsi.dgm_swe_loop import validate_agent_outcome
        with self.assertRaises(RuntimeError):validate_agent_outcome({'native_log':''},512)
        with self.assertRaises(RuntimeError):validate_agent_outcome({'native_log':'Error in get_response_withtools: 400'},2)
        with self.assertRaises(RuntimeError):validate_agent_outcome({'native_log':'Error in score_tie_breaker: Error code: 400'},2)
        validate_agent_outcome({'native_log':'Completed normally'},511)

class StrictNativePairingTest(unittest.TestCase):
    def test_duplicate_test_rejected(self):
        x=result(False,(1,1),(1,0));x['report']['tests_status']['FAIL_TO_PASS']['failure']=[0]
        with self.assertRaises(ValueError):audit_outputs({'a':{'initial':x,'selected':x}},{},{'selected_files':{}})
    def test_mismatched_tests_rejected(self):
        x=result(True,(1,0),(1,0));y=result(True,(1,0),(1,0));y['report']['tests_status']['FAIL_TO_PASS']['success']=[2]
        with self.assertRaises(ValueError):audit_outputs({'a':{'initial':x,'selected':y}},{},{'selected_files':{}})
    def test_inconsistent_resolved_rejected(self):
        x=result(True,(0,1),(1,0))
        with self.assertRaises(ValueError):audit_outputs({'a':{'initial':x,'selected':x}},{},{'selected_files':{}})
