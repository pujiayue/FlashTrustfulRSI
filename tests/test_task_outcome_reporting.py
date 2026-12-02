"""Completed evaluation and correct task answers are different observations."""
import unittest
from trustrsi.experiments.reports.task_outcomes import representative_attempt, task_outcome_label


class TaskOutcomeReportingTests(unittest.TestCase):
    def test_completed_zero_score_is_not_labelled_task_success(self):
        label = task_outcome_label({'state':{'status':'completed'},'task_outcomes':{'heldout':[
            {'role':'selected','native_status':'finished','metrics':{'success':0}}]}})
        self.assertIn('任务成功 0/1 次',label)
        self.assertNotIn('任务成功 1/1',label)

    def test_observed_error_is_not_replaced_with_an_unmeasured_score(self):
        label = task_outcome_label({'source_task_errors':[{'error_message':'max_iterations=64'}]})
        self.assertIn('最终留出未判分',label)
        self.assertEqual(task_outcome_label(None),'尚无任务执行结果')

    def test_controls_cannot_represent_a_native_evolution_run(self):
        control = {'state':{'status':'completed'},'online_verified':True,'online_calls':100,
                   'fixed_retry_only':True}
        native = {'state':{'status':'completed'},'online_verified':True,'online_calls':10}
        self.assertIs(representative_attempt([native,control]),native)
        self.assertIsNone(representative_attempt([control]))

    def test_only_existing_native_source_score_is_shown_as_zero(self):
        attempt = {'source_task_errors':[{'error_message':'iteration limit'}],
                   'source_task_outcomes':[{'native_status':'error','metrics':{'reward':0}}]}
        self.assertIn('已判0分',task_outcome_label(attempt))
        attempt['source_task_outcomes'][0]['metrics'] = {}
        self.assertNotIn('0分',task_outcome_label(attempt))

    def test_only_running_a_control_does_not_verify_an_rsi_combination(self):
        from trustrsi.experiments.reports.coverage import grid
        inventory={'algorithms':['a'],'harnesses':['h'],'benchmarks':['b']}
        control={'algorithm':'a','harness':'h','source_benchmark':'b','audit_benchmarks':[],
                 'state':{'status':'completed'},'online_verified':True,'fixed_retry_only':True,
                 'batch':'/fixture/control','job_id':'control'}
        cell, = grid(inventory,[control])
        self.assertEqual(cell['status'],'not_verified')
