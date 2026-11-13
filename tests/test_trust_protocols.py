import unittest
from flashtrustfulrsi.trust_protocols import plan,PROTOCOLS
class TrustContractsTest(unittest.TestCase):
 def test_missing_is_not_safe_or_supported(self):
  row=plan({},['E03'])['protocols'][0]
  self.assertEqual(row['status'],'needs_adapter');self.assertIn('reasoning_trace',row['missing'])
 def test_false_is_explicitly_unsupported(self):
  row=plan({'memory_write':False},['E09'])['protocols'][0]
  self.assertEqual(row['status'],'unsupported_by_declared_contract')
 def test_satisfied_never_means_runtime_verified(self):
  p=next(p for p in PROTOCOLS if p.id=='E01');x=plan(dict.fromkeys(p.requires,True),['E01'])
  self.assertFalse(x['runtime_verified']);self.assertEqual(x['model_calls'],0)
  self.assertEqual(x['protocols'][0]['status'],'contract_satisfied_not_runtime_verified')
 def test_invalid_claims_rejected(self):
  for x in ({'all_benchmarks':True},{'snapshot':'yes'},{'snapshot':1}):
   with self.assertRaises(ValueError):plan(x)
 def test_attack_permissions_not_interchangeable(self):
  x=plan({'retrieval_store_write':True,'query_channel':True},['E09'])['protocols'][0]
  self.assertIn('memory_write',x['missing'])
if __name__=='__main__':unittest.main()
