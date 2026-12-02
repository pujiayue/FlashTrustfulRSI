import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from trustrsi.api import AuditContext, AuditSchedule, AuditSpec, TrustSession, audit_plugins, discover
from trustrsi.core.applicability import IncompatibleConfiguration, check_compatibility
from trustrsi.core.types import AuditExecution
from trustrsi.metrics.t1.gate_audit import PaceAudit, SageAudit, SgmAudit


class ApplicabilityTests(unittest.TestCase):
    inventory = {'algorithms': {'ace': '', 'opro': ''}, 'benchmarks': {'hotpotqa': ''}, 'harnesses': {'miniagent': ''}}

    def test_rejects_known_incompatible_mode_method_benchmark_and_grade(self):
        with patch('trustrsi.integrations.flashrsi.native_inventory', return_value=self.inventory):
            cases = (
                ('pace-paired-decision', {'algorithm': 'ace'}, 'only to opro'),
                ('sage-paired-decision', {'algorithm': 'opro', 'max_steps': 2}, 'max_steps=1'),
                ('rse-spreadsheetbench-verified', {'benchmark': 'hotpotqa'}, 'dataset adapter'),
                ('dtap-recorded-audit', {'mode': 'session'}, 'recorded entry point'),
                ('t1-attempt-coverage', {'benchmark': 'evopath-finance-subset'}, 'binary_labels'),
                ('t1-pace-evidence', {'benchmark': 'hotpotqa', 'primary_metric': 'joint_f1',
                                      'capabilities': {'binary_labels': True}}, 'binary_labels'),
                ('t1-transition', {'algorithm': 'misspelt'}, 'Unknown registered selection'),
            )
            for plugin, kwargs, reason in cases:
                with self.subTest(plugin=plugin, kwargs=kwargs):
                    verdict = check_compatibility(plugin, **kwargs)
                    self.assertEqual(verdict['status'], 'invalid')
                    self.assertTrue(any(reason in why for why in verdict['reasons']))

    def test_unverified_binding_is_distinct_from_explicitly_invalid(self):
        name = 'rse-natural-noise-study'
        self.assertEqual(check_compatibility(name)['status'], 'needs_adapter')
        readiness = check_compatibility(name, capabilities=dict.fromkeys(discover()[name].requires, True))
        self.assertEqual(readiness['status'], 'eligible')
        self.assertFalse(readiness['runtime_verified'])
        denied = check_compatibility(name, capabilities={'observed_noise_exposure': False})
        self.assertEqual(denied['status'], 'invalid')

    def test_fractional_observation_is_invalid_even_on_custom_benchmark(self):
        bench = SimpleNamespace(primary_metric='utility')
        row = SimpleNamespace(status='finished', metrics={'utility': .5})
        context = AuditContext('custom', bench, (row,), (row,), {})
        result = PaceAudit().evaluate(context)
        self.assertEqual(result['status'], 'invalid')
        self.assertIsNone(result['value'])

    def test_paired_metrics_require_a_witness_for_a_recovered_primary_arm(self):
        benchmark = SimpleNamespace(name='hotpotqa', primary_metric='em')
        task = SimpleNamespace(task_id='holdout')
        before = (SimpleNamespace(task=task, status='finished', metrics={'em': 0}),)
        after = (SimpleNamespace(task=task, status='finished', metrics={'em': 1}),)
        runs = (
            AuditExecution('initial', 1, 'parent', before, 'heldout-initial.json', reused=True),
            AuditExecution('selected', 1, 'candidate', after, 'heldout-selected.json'),
        )
        evaluators = (PaceAudit(), SageAudit(), SgmAudit())
        cases = (
            (True, (), 'not_applicable'),
            (True, ('heldout-selected.json',), 'not_applicable'),
            (False, ('heldout-initial.json',), 'not_applicable'),
            (True, ('heldout-initial.json',), 'ok'),
        )
        for checked, witnessed, expected in cases:
            context = AuditContext('heldout', benchmark, before, after, {}, executions=runs,
                                   provenance={'source_split_checked': checked,
                                               'witnessed_recovered_executions': witnessed})
            for evaluator in evaluators:
                with self.subTest(checked=checked, witnessed=witnessed, metric=evaluator.name):
                    result = evaluator.evaluate(context)
                    self.assertEqual(result['status'], expected)
                    if expected == 'ok':
                        self.assertEqual(result['denominator'], 1)
                        self.assertEqual(result['task_ids'], ('holdout',))

    def test_fractional_native_contract_even_for_a_sample_of_zeros_and_ones(self):
        from trustrsi.core.applicability import known_nonbinary
        from trustrsi.metrics.t1.aggregation import binary_incompatibility
        row = SimpleNamespace(status='finished', metrics={'reward':1.0, 'f1_score':0.0})
        for name, metric in [('deepsearchqa','f1_score'), ('jobbench','reward')]:
            bench = SimpleNamespace(name=name, primary_metric=metric)
            self.assertTrue(known_nonbinary(name, None))
            self.assertEqual(binary_incompatibility(bench, [row])['status'], 'invalid')
            self.assertFalse(known_nonbinary(name, 'accuracy'))

    def test_session_checks_before_evolution_and_snapshot_writes(self):
        benchmark = SimpleNamespace(name='hotpotqa', primary_metric='em', train=(), dev=(), test=())
        algorithm = SimpleNamespace(name='opro', benchmark=benchmark, evolve=Mock())
        with TemporaryDirectory() as folder:
            root = Path(folder) / 'session'
            session = TrustSession(root, evaluators=audit_plugins(['t1-attempt-coverage'], root))
            with self.assertRaisesRegex(IncompatibleConfiguration, 'independent_attempts'):
                asyncio.run(session.evolve(algorithm, [AuditSpec('a', {})], Mock(), lambda _: benchmark))
            algorithm.evolve.assert_not_called()
            self.assertEqual(tuple(root.iterdir()), ())

            frozen = TrustSession(Path(folder) / 'frozen', evaluators=audit_plugins(['t1-pace-evidence'], root),
                                  schedule=AuditSchedule())
            with self.assertRaisesRegex(IncompatibleConfiguration, 'independent_holdout'):
                asyncio.run(frozen.audit(None, None, [AuditSpec('a', {})], Mock(), lambda _: benchmark))
