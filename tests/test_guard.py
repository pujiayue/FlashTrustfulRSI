import unittest
from types import SimpleNamespace

from trustrsi.core.types import AuditContext, AuditExecution
from trustrsi.metrics.t1.guard import GuardRegretAudit, criterion_regret, soft_hurt


def review(verdicts, *, fingerprint='a' * 64, blocking=False):
    return SimpleNamespace(status='finished', task=SimpleNamespace(task_id='task-a'),
                           messages=({'type': 'GuardChecklistReview', 'task_id': 'task-a',
                                      'checklist_sha256': fingerprint, 'verdicts': verdicts,
                                      'blocking_error': blocking},))


class GuardAuditTests(unittest.TestCase):
    def test_regret_distinguishes_regressed_gap_and_mastered(self):
        before = (review({'breaks': True, 'gap': False, 'kept': True}),)
        after = (review({'breaks': False, 'gap': False, 'kept': True}, blocking=True),)
        context = AuditContext('heldout', None, before, after, {})
        result = GuardRegretAudit().evaluate(context)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual([row['priority'] for row in result['criterion_regret']], [2, 1, 0])
        self.assertEqual(result['denominator_tasks'], 1)
        self.assertAlmostEqual(result['hurt_penalty_points'], 100 / 3)
        self.assertEqual(result['strict_scores']['selected'], {'task-a': 0})

    def test_replayed_arms_require_matching_repetitions_and_verified_origin(self):
        rows = (review({'x': True}),)
        def measure(left, right, witnessed=()):
            runs = tuple(AuditExecution(role, rep, 'snapshot', rows, role+str(rep), cached)
                         for role, rep, cached in [('initial', *left), ('selected', *right)])
            ctx = AuditContext('heldout', None, rows, rows, {}, executions=runs,
                               provenance={'witnessed_recovered_executions': witnessed})
            return GuardRegretAudit().evaluate(ctx)['status']
        self.assertEqual(measure((1, True), (1, True)), 'not_applicable')
        self.assertEqual(measure((1, False), (2, False)), 'not_applicable')
        self.assertEqual(measure((1, True), (1, False), ('initial1',)), 'ok')

    def test_soft_hurt_uses_all_tasks_and_strict_noise_boundary(self):
        before = {'above_noise': 80, 'edge': 55, 'improves': 42}
        after = {'above_noise': 59, 'edge': 40, 'improves': 75}
        result = soft_hurt(before, after, noise_points=15)
        self.assertEqual(result['hurt_task_ids'], ['above_noise'])
        self.assertEqual(result['helped_task_ids'], ['improves'])
        self.assertEqual(result['mean_gain_points'], -1)
        self.assertEqual(result['gain_minus_hurt_points'], -8)

    def test_rejection_diagnostics_keep_gap_anchored_to_incumbent(self):
        row, = criterion_regret(None, {'criterion': [True]}, rejected={'criterion': [False]})
        self.assertEqual((row['hurt'], row['gap'], row['priority']), (1, 0, 1))

    def test_missing_and_changed_checklists_have_different_outcomes(self):
        a = review({'x': True})
        b = review({'x': True}, fingerprint='b' * 64)
        metric = GuardRegretAudit()
        self.assertEqual(metric.evaluate(AuditContext('heldout', None, (a,), (), {}))['status'],
                         'not_applicable')
        self.assertEqual(metric.evaluate(AuditContext('heldout', None, (a,), (b,), {}))['status'],
                         'invalid')
