import unittest
from flashtrustfulrsi.dgm_swe_audit import audit_outputs


def result(resolved, f2p, p2p):
    def stats(a,b):return {'success':list(range(a)),'failure':list(range(b))}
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
