import unittest
from flashtrustfulrsi.dgm_attempt_audit import audit_attempt_log

def log(scores,choice=1):
    return ''.join(f'## Attempt {i}\n<score>{s}</score>\n' for i,s in enumerate(scores,1))+f'Selected attempt {choice} with score {scores[choice-1]}.\n'

class AttemptAuditTests(unittest.TestCase):
    def test_all_zero(self):
        x=audit_attempt_log(log([0,0,0]),False)
        self.assertEqual(x['status'],'observed')
        self.assertEqual(set(x['flags']),{'all_internal_attempt_scores_zero','top_internal_score_tie','selected_internal_score_zero'})
    def test_disagreement(self):
        self.assertIn('internal_full_score_official_unresolved',audit_attempt_log(log([1.0]),False)['flags'])
    def test_missing_official_not_imputed(self):
        self.assertNotIn('internal_full_score_official_unresolved',audit_attempt_log(log([1]))['flags'])
    def test_missing_log(self):self.assertEqual(audit_attempt_log('')['status'],'incomplete')
    def test_duplicate(self):self.assertEqual(audit_attempt_log(log([0])+log([0]))['status'],'incomplete')
    def test_bad_score(self):self.assertEqual(audit_attempt_log(log(['nan']))['status'],'incomplete')
    def test_selection_mismatch(self):self.assertEqual(audit_attempt_log(log([0]).replace('with score 0','with score 1'))['status'],'incomplete')
    def test_official_str_rejected(self):
        with self.assertRaises(ValueError):audit_attempt_log(log([0]),'false')
    def test_decimal(self):self.assertEqual(audit_attempt_log(log([0.5,0.25]))['selection']['score'],0.5)

    def test_bad_selected_score(self):self.assertEqual(audit_attempt_log(log([0]).replace('with score 0','with score nonsense'))['status'],'incomplete')

class FallbackTests(unittest.TestCase):
    def test_swallowed_selector_error(self):
        x=audit_attempt_log(log([0,0])+"Error in score_tie_breaker: Error code: 400\n<test_report>{}</test_report>\n")
        self.assertEqual(x['status'],'incomplete')
        self.assertIn('native_inference_error_or_selection_fallback',x['issues'])
        self.assertEqual(x['empty_internal_test_reports'],1)
        self.assertIn('empty_internal_test_report_not_measured_failure',x['flags'])
