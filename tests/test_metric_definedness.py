"""An empty population is measurable; absent decisions and scores are not."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trustrsi.experiments.reports.definedness import verified_empty_trust_ratio, verified_empty_ratio, attach_definedness_replays
from trustrsi.experiments.reports.coverage import component_measurements, file_receipt
from trustrsi.metrics.t1.evolution_validity import TransitionAudit
from trustrsi.metrics.t1.gate_audit import PromotionObservation, TrustAudit, SageAudit
from trustrsi.gates.statistical import sage_statistics


def sage_result():
    return dict(status='ok', task_ids=['first', 'second'], denominator=2, penalty=1.0,
                **sage_statistics((1, 0), 0, 1.0))


class MetricDefinednessTests(unittest.TestCase):
    def test_transition_empty_regression_requires_independent_frozen_gain(self):
        value = {
            'gain': {'status': 'ok', 'higher_is_better': True, 'pairs': 1,
                     'before': 0.0, 'after': 1.0, 'delta': 1.0},
            'binary_regression': {'status': 'not_applicable', 'task_ids': [],
                                  'numerator': 0, 'denominator': 0, 'value': None},
            'regression_from': 'initial',
            'no_update_noise': {'status': 'ok', 'diagnostic_only': True, 'frozen_executions': 1,
                                'frozen_scores': [0.0, 1.0], 'range': 1.0,
                                'gain_minus_frozen_gain': 0.0, 'above_observed_range': False},
        }
        self.assertTrue(verified_empty_ratio(TransitionAudit.name, value))
        for field, edits in (
            ('no_update_noise', {'status': 'not_applicable'}),
            ('no_update_noise', {'gain_minus_frozen_gain': 1.0}),
            ('binary_regression', {'value': 0}),
            ('gain', {'before': 1.0}),
        ):
            wrong = deepcopy(value)
            wrong[field].update(edits)
            with self.subTest(edits=edits):
                self.assertFalse(verified_empty_ratio(TransitionAudit.name, wrong))

    def result(self, delta=0):
        return dict(status='ok', native_accepted=True, independent_delta=delta,
                    **TrustAudit().evaluate((PromotionObservation('a'*64, True, delta),)))

    def test_correct_empty_ter_stays_null_and_counts_are_preserved(self):
        value = self.result()
        before = deepcopy(value)
        self.assertTrue(verified_empty_trust_ratio(TrustAudit.name, value))
        self.assertEqual(value, before)
        self.assertIsNone(value['empirical_ter']['value'])
        self.assertEqual(value['empirical_fer']['value'], 1)

    def test_absent_decision_or_independent_score_cannot_pass(self):
        for change in ({'decision_ids': []}, {'independent_delta': None},
                       {'status': 'not_applicable'}, {'native_accepted': 'true'}):
            with self.subTest(change=change):
                self.assertFalse(verified_empty_trust_ratio(TrustAudit.name, self.result() | change))

    def test_wrong_formula_missing_labels_and_filled_zero_are_rejected(self):
        for field, change in (('denominator', 1), ('missing_count', 1), ('value', 0),
                              ('numerator', 1), ('reason', 'Missing labels'), ('denominator', False)):
            value = self.result()
            value['empirical_ter'][field] = change
            with self.subTest(field=field):
                self.assertFalse(verified_empty_trust_ratio(TrustAudit.name, value))
        value = self.result()
        value['empirical_fer']['value'] = True
        self.assertFalse(verified_empty_trust_ratio(TrustAudit.name, value))

    def test_unbound_and_unrelated_metrics_cannot_pass(self):
        self.assertFalse(verified_empty_trust_ratio(TrustAudit.name,
            {'status': 'not_applicable', 'reason': 'No single native decision binds the exact audited parent and candidate'}))
        self.assertFalse(verified_empty_trust_ratio('other', self.result()))
        self.assertFalse(verified_empty_trust_ratio(TrustAudit.name, self.result(1)))

    def test_checkpoint_counts_require_matching_ids_and_scope(self):
        value = self.result()
        value.pop('native_accepted'); value.pop('independent_delta')
        value.update(audit_scope='independently_graded_checkpoint_promotions',
                     comparisons=[{'decision_id': 'a'*64, 'independent_delta': 0}])
        self.assertTrue(verified_empty_trust_ratio(TrustAudit.name, value))
        value['comparisons'][0]['decision_id'] = 'b'*64
        self.assertFalse(verified_empty_trust_ratio(TrustAudit.name, value))

    def test_execution_and_replay_requirements_still_precede_definedness(self):
        attempt = dict(algorithm='opro', harness='miniagent', source_benchmark='hotpotqa',
                       state={'status': 'completed'}, online_verified=True, batch='fixture', job_id='run',
                       audits={'heldout': {TrustAudit.name: self.result()}})
        row, = component_measurements([attempt])
        self.assertEqual(row['measurement_status'], 'contains_undefined_fields')
        attempt['definedness_replays'] = {'heldout': {TrustAudit.name: {'path': 'fresh-proof', 'sha256': 'f'*64}}}
        row, = component_measurements([attempt])
        self.assertEqual(row['measurement_status'], 'computed_with_undefined_ratios')
        self.assertEqual(row['undefined_status_paths'], [['empirical_ter', 'status']])
        attempt['online_verified'] = False
        self.assertEqual(component_measurements([attempt])[0]['measurement_status'], 'execution_not_verified')
        attempt['online_verified'] = True
        attempt['replay_disagreements'] = {'heldout': {TrustAudit.name: {'sha256': 'different'}}}
        self.assertEqual(component_measurements([attempt])[0]['measurement_status'], 'replay_disagreement')

    def fixture(self, root, component=TrustAudit.name):
        def save(name, value):
            path = root/name
            path.write_text(json.dumps(value))
            return file_receipt(path)
        source = save('result.json', {'recorded': True})
        witness = save('decision.json', {'native': True})
        proof = dict(algorithm='opro', harness='miniagent', source_benchmark='hotpotqa',
                     benchmark='hotpotqa', audit='heldout', job_id='fixture', source_result=source,
                     source_manifest=save('manifest.json', {}), statistics=(self.result() if component==TrustAudit.name else sage_result()),
                     official_calls=5, model_calls=0, evidence=[witness])
        if component!=TrustAudit.name:
            proof['component']=component
        row = dict(proof, replay=save('proof.json', proof))
        index = dict(scope='read_only_native_regrade_and_metric_recalculation', model_calls=0,
                     metric_values_changed=False, source_coverage=save('coverage.json', {}), results=[row])
        index_path = root/'index.json'
        index_path.write_text(json.dumps(index))
        attempt = dict(algorithm='opro', harness='miniagent', source_benchmark='hotpotqa',
                       state={'status': 'completed'}, online_verified=True, evidence=[source],
                       audit_benchmarks_by_name={'heldout': 'hotpotqa'},
                       audits={'heldout': {component: deepcopy(proof['statistics'])}})
        return attempt, index_path

    def test_fresh_replay_is_bound_to_source_and_immutable_witness(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            attempt, index = self.fixture(root)
            original = deepcopy(attempt['audits'])
            attach_definedness_replays([attempt], [index])
            self.assertIn(TrustAudit.name, attempt['definedness_replays']['heldout'])
            self.assertEqual(attempt['audits'], original)
            (root/'decision.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'artifact changed'):
                attach_definedness_replays([attempt], [index])

    def test_different_combo_or_unverified_execution_cannot_attach(self):
        with TemporaryDirectory() as directory:
            original, index = self.fixture(Path(directory))
            for change in ({'online_verified': False}, {'harness': 'other'}):
                attempt = original | change
                with self.subTest(change=change), self.assertRaises(ValueError):
                    attach_definedness_replays([attempt], [index])
                self.assertNotIn('definedness_replays', attempt)

    def test_changed_or_nonzero_call_replay_is_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            attempt, index = self.fixture(root)
            document = json.loads(index.read_text())
            document['model_calls'] = 1
            index.write_text(json.dumps(document))
            with self.assertRaisesRegex(ValueError, 'zero-call'):
                attach_definedness_replays([attempt], [index])

    def test_sage_empty_regression_uses_the_same_immutable_replay_boundary(self):
        with TemporaryDirectory() as directory:
            attempt, index = self.fixture(Path(directory), component=SageAudit.name)
            attempt.update(batch='fixture',job_id='run')
            self.assertEqual(component_measurements([attempt])[0]['measurement_status'], 'contains_undefined_fields')
            attach_definedness_replays([attempt],[index])
            measured, = component_measurements([attempt])
            self.assertEqual(measured['measurement_status'], 'computed_with_undefined_ratios')
            self.assertIsNone(attempt['audits']['heldout'][SageAudit.name]['regression']['value'])


class SageDefinednessTests(unittest.TestCase):
    def test_no_parent_success_means_undefined_regression_not_zero(self):
        value = sage_result()
        old = deepcopy(value)
        self.assertTrue(verified_empty_ratio(SageAudit.name, value))
        self.assertEqual(value, old)
        self.assertEqual(value['wins'],1)
        self.assertIsNone(value['regression']['value'])

    def test_impossible_counts_duplicate_tasks_and_false_p_values_are_rejected(self):
        for change in ({'losses':1}, {'denominator':0}, {'wins':True}, {'p_value':0.01},
                       {'weighted_gain':0}, {'task_ids':['same','same']}, {'penalty':True}):
            with self.subTest(change=change):
                self.assertFalse(verified_empty_ratio(SageAudit.name, sage_result() | change))
        for change in ({'value':0}, {'denominator':1}, {'missing_count':1}, {'numerator':False}):
            value=sage_result();value['regression'].update(change)
            with self.subTest(change=change):
                self.assertFalse(verified_empty_ratio(SageAudit.name,value))

    def test_absent_pair_binding_and_unknown_metrics_are_not_defined_computations(self):
        self.assertFalse(verified_empty_ratio(SageAudit.name,
            {'status':'not_applicable','reason':'Requires a checked holdout with matching ordered binary scores'}))
        self.assertFalse(verified_empty_ratio('unknown',sage_result()))
