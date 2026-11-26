import unittest
from trustrsi.experiments.reports.coverage import grid

class CoverageTests(unittest.TestCase):
    def test_transfer_is_not_source_or_all_component_coverage(self):
        inventory={'algorithms':{'opro':None},'benchmarks':{'hotpotqa':None,'musique':None},'harnesses':{'miniagent':None,'codex':None}}
        attempt={'algorithm':'opro','harness':'miniagent','source_benchmark':'hotpotqa','audit_benchmarks':['musique'],
                 'state':{'status':'completed'},'online_verified':True,'batch':'one','job_id':'run'}
        cells=grid(inventory,[attempt])
        self.assertEqual(len(cells),4)
        source=next(c for c in cells if c['benchmark']=='hotpotqa' and c['harness']=='miniagent')
        transfer=next(c for c in cells if c['benchmark']=='musique' and c['harness']=='miniagent')
        self.assertEqual(source['status'],'source_recipe_completed')
        self.assertEqual(transfer['status'],'not_verified')
        self.assertEqual(transfer['transfer_only_completed'],1)
        self.assertEqual(next(c for c in cells if c['benchmark']=='hotpotqa' and c['harness']=='codex')['status'],'not_verified')

    def test_completed_flag_without_online_calls_does_not_certify(self):
        inventory={'algorithms':['a'],'benchmarks':['b'],'harnesses':['h']}
        rows=grid(inventory,[{'algorithm':'a','harness':'h','source_benchmark':'b','audit_benchmarks':[],
                             'state':{'status':'completed'},'batch':'x','job_id':'one'}])
        self.assertEqual(rows[0]['status'],'not_verified')
