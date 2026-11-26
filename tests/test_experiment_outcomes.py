import unittest
from types import SimpleNamespace as NS
from trustrsi.core.results import ComponentStatus, MetricResult
from trustrsi.experiments.outcomes import audit_outcome, result_issues
from trustrsi.metrics.t1.aggregation import primary_pair


class OutcomeTests(unittest.TestCase):
    def test_nested_failure_is_not_hidden_by_parent_success(self):
        result = {'heldout': {'t1-transition': {'status': 'ok', 'gain': {
            'status': 'invalid', 'reason': 'unaligned task identities', 'value': None}}}}
        outcome = audit_outcome(result)
        self.assertEqual(outcome['status'], 'incomplete')
        self.assertEqual(outcome['metric_issues'][0]['path'], ['heldout', 't1-transition', 'gain'])

    def test_zero_denominator_does_not_invalidate_an_otherwise_complete_audit(self):
        result = {'t1-transition': {'gain': {'status': 'ok', 'delta': 0},
            'regression': {'status': 'not_applicable', 'value': None, 'denominator': 0}}}
        self.assertEqual(audit_outcome(result), {'status': 'completed', 'metric_issues': []})

    def test_typed_metrics_and_nested_batches_use_the_same_status_rules(self):
        result = MetricResult('failed', ComponentStatus.BLOCKED, None, reason='missing scorer')
        self.assertEqual(result_issues({'metrics': [result]})[0]['path'], ['metrics', 0])
        self.assertEqual(result_issues(result)[0]['status'], 'blocked')

    def test_absent_native_score_is_missing_evidence_not_an_undefined_metric(self):
        context = NS(benchmark=NS(primary_metric='em'))
        row = NS(status='finished', metrics={})
        self.assertEqual(primary_pair(context, [row], [row])['status'], 'incomplete')

    def test_failed_execution_and_missing_native_metric_never_complete(self):
        for state in ('execution_error', 'missing_metric'):
            with self.subTest(state=state):
                self.assertEqual(audit_outcome({'native': {'status': state}})['status'], 'incomplete')

    def test_python_module_propagates_the_public_cli_exit_status(self):
        import runpy
        from unittest.mock import patch
        with patch('trustrsi.cli.main', return_value=3), self.assertRaises(SystemExit) as error:
            runpy.run_module('trustrsi', run_name='__main__')
        self.assertEqual(error.exception.code, 3)
