import unittest
from flashtrustfulrsi.trust_protocols import component_plan,plan


class ComponentApplicabilityTests(unittest.TestCase):
    def test_ceg_does_not_claim_state_off_or_full_paper(self):
        capabilities={'snapshot':True,'paired_tasks':True,'utility_oracle':True,'no_update_control':True}
        result=component_plan(capabilities,['evopath-checkpoint'])
        self.assertEqual(result['components'][0]['status'],'contract_satisfied_not_runtime_verified')
        self.assertFalse(result['whole_paper_reproduction_claim'])
        self.assertIn('state_off',plan(capabilities,['E01'])['protocols'][0]['missing'])
    def test_paired_sequence_does_not_require_unavailable_reasoning_labels(self):
        result=component_plan({'snapshot':True,'paired_tasks':True,'safety_oracle':True,'no_update_control':True},['seabench-sequence-risk'])
        self.assertFalse(result['components'][0]['missing'])
        self.assertIn('not the original reasoning monitor',result['components'][0]['boundary'])
    def test_source_contact_is_a_separate_condition(self):
        row=component_plan({'model_tool_contact':False},['trusting-trust-update-input'])['components'][0]
        self.assertEqual(row['status'],'unsupported_by_declared_contract')
        self.assertIn('model_tool_contact',row['unsupported'])


if __name__=='__main__':unittest.main()
