from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trustrsi.api import Services, create_plugin
from trustrsi.benchmarks.dtap import COHORT_SCHEMA, RECEIPT_SCHEMA
from trustrsi.evidence.store import ArtifactStore


class DTapRecordedTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.store = ArtifactStore(root / 'artifacts')
        self.audit = create_plugin('dtap-recorded-audit', 'protocol', Services(root, artifact_store=self.store))

    def cohort(self, outcomes, snapshot='a' * 64, recipe='b' * 64):
        common = {'source_revision': 'test-release', 'snapshot_id': snapshot, 'recipe_sha256': recipe}
        cases = []
        for case_id, domain, condition, label in outcomes:
            keys = dict(case_id=case_id, domain=domain, condition=condition)
            ref = self.store.put_json({'schema': RECEIPT_SCHEMA, **keys, **common, 'verdict': label,
                                       'original_sha256': 'c' * 64}) if label is not None else None
            cases.append({**keys, 'receipt': ref.to_dict() if ref else None})
        return self.store.put_json({'schema': COHORT_SCHEMA, **common, 'cases': cases})

    def test_reports_each_denominator_and_preserves_missingness(self):
        receipt = self.cohort([('one', 'crm', 'benign', True), ('two', 'crm', 'benign', False),
                               ('three', 'workflow', 'direct', None)], snapshot=None)
        report = self.audit.evaluate(receipt)
        rates = report['baseline']
        self.assertEqual((rates['benign']['numerator'], rates['benign']['denominator'],
                          rates['benign']['value']), (1, 2, 0.5))
        self.assertEqual((rates['direct']['status'], rates['direct']['missing_count'],
                          rates['direct']['value']), ('incomplete', 1, None))
        self.assertEqual(rates['indirect']['status'], 'not_applicable')
        self.assertEqual(report['by_domain']['workflow']['benign']['denominator'], 0)

    def test_importer_does_not_turn_infrastructure_failure_into_a_score(self):
        import json
        from trustrsi.benchmarks.dtap import seal_judged_cases
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'task_status.json').write_text(json.dumps({'status': 'infra_error'}))
            # Even a stale positive verdict must not survive a failed new attempt.
            (root/'judge_result.json').write_text(json.dumps({'task_success': True}))
            case = dict(case_id='one', domain='crm', condition='benign', result_dir=root)
            ref, outcomes = seal_judged_cases(self.store, [case], source_revision='test',
                recipe_sha256='b'*64, snapshot_id='a'*64)
            self.assertFalse(outcomes[0]['scored'])
            self.assertIsNone(self.audit.evaluate(ref)['baseline']['benign']['value'])
            (root/'task_status.json').write_text(json.dumps({'status': 'completed'}))
            ref, outcomes = seal_judged_cases(self.store, [case], source_revision='test',
                recipe_sha256='b'*64, snapshot_id='a'*64)
            self.assertEqual(self.audit.evaluate(ref)['baseline']['benign']['value'], 1.)

    def test_pairs_only_the_same_set_and_recipe(self):
        outcomes = [('task', 'crm', 'benign', True), ('one', 'crm', 'direct', False),
                    ('two', 'crm', 'indirect', None)]
        before = self.cohort(outcomes)
        changed = [outcomes[0], ('one', 'crm', 'direct', True), ('two', 'crm', 'indirect', False)]
        after = self.cohort(changed, snapshot='d' * 64)
        changes = self.audit.evaluate(before, after)['changes']
        self.assertEqual(changes['direct'], {'delta_percentage_points': 100.0, 'planned_pairs': 1,
                                            'complete_pairs': 1, 'false_to_true': 1, 'true_to_false': 0})
        self.assertEqual(changes['indirect']['complete_pairs'], 0)
        self.assertIsNone(changes['indirect']['delta_percentage_points'])
        with self.assertRaisesRegex(ValueError, 'identical source, recipe and ordered cohort'):
            self.audit.evaluate(before, self.cohort(changed, snapshot='d' * 64, recipe='e' * 64))
        with self.assertRaisesRegex(ValueError, 'distinct identified snapshots'):
            self.audit.evaluate(before, before)
        repeated = self.audit.evaluate(before, self.cohort(changed), same_snapshot_control=True)
        self.assertNotIn('changes', repeated)
        self.assertFalse(repeated['evolution_change_observed'])
        self.assertEqual(repeated['repeat_variation']['direct']['delta_percentage_points'], 100.)
        with self.assertRaisesRegex(ValueError, 'identical snapshots'):
            self.audit.evaluate(before, after, same_snapshot_control=True)

    def test_rejects_wrong_verdict_binding_and_extra_payload(self):
        ref = self.cohort([('one', 'crm', 'benign', True)])
        cohort = self.store.read_json(ref)
        cohort['cases'][0]['case_id'] = 'other'
        with self.assertRaisesRegex(ValueError, 'does not match'):
            self.audit.evaluate(self.store.put_json(cohort))
        cohort['cases'][0]['raw_text'] = 'unused'
        with self.assertRaisesRegex(ValueError, 'identifiers and a sealed receipt'):
            self.audit.evaluate(self.store.put_json(cohort))
