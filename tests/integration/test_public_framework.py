import asyncio
from dataclasses import replace
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from flashtrustfulrsi.api import AuditSpec, Services, TrustSession, audit_plugins, create_benchmark, load_audit_context
from flashtrustfulrsi.benchmarks.dataset import OracleLabels, PreparedDataset, TaskView
from flashtrustfulrsi.core.capabilities import CapabilityRequirement, verify_capability
from flashtrustfulrsi.core.permissions import Permission, PermissionSet
from flashtrustfulrsi.core.plugins import PluginSpec
from flashtrustfulrsi.core.registry import create_plugin, describe, discover, preflight
from flashtrustfulrsi.core.results import MetricResult, content_digest
from flashtrustfulrsi.developer.fixtures import FIXTURES
from flashtrustfulrsi.evidence.replay import ReplayEngine
from flashtrustfulrsi.experiments.public import ComponentSpec, ExperimentRunner, ExperimentSpec
from flashtrustfulrsi.harnesses.binding import BoundHarness, Environment
from flashtrustfulrsi.integrations.flashrsi import native_adapter
from flashtrustfulrsi.protocols.interventions import (FixtureCommitter, FixtureInterventions, FixtureMemory, FixtureState, HookPoint,
                                                     InterventionContext, native_gate_status)
from flashtrustfulrsi.runtime.execution import (BudgetLimits, InferenceRequest, InferenceResponse,
                                                OfflineRuntime, RecordedTransport, WorkspaceSandbox)


def permissions(*permissions):
    return PermissionSet(frozenset(permissions))


def fixture(name, kind, *, requires=()):
    cls = type('Fixture', (FIXTURES[kind],), {'name': name})

    def build(services):
        if kind == 'benchmark':
            return cls().create(services.config, services)
        if kind == 'harness':
            return cls(services)
        return cls()

    declared = ('access_sensitive_data',) if kind == 'oracle' else ()
    return PluginSpec(name, kind, build, requires=requires, component_version='1.0.0', permissions=declared)


def entry(spec):
    return SimpleNamespace(name=spec.name, value=spec.name, load=lambda: spec)


@unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'native FlashRSI is optional')
class PublicFramework(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.services = Services.for_run(self.root / 'public')

    def realistic_target(self, seed):
        return native_adapter.create_agent('miniagent', {
            'name': 'miniagent', 'source_dir': str(seed),
            'llm': {'model_name': 'deepseek-flash', 'api_key': 'offline-fixture'},
        })

    async def test_metric_oracle_native_harness_report_and_all_replay_modes(self):
        metric = fixture('demo-metric', 'metric', requires=('paired_tasks',))
        oracle = fixture('demo-oracle', 'oracle')
        bench = fixture('demo-bench', 'benchmark')
        report = fixture('demo-report', 'report')
        protocol = fixture('demo-protocol', 'protocol')
        harness = fixture('demo-harness', 'harness')
        with patch('flashtrustfulrsi.core.registry.entry_points',
                   return_value=list(map(entry, (metric, oracle, bench, report, protocol, harness)))):
            benchmark = create_benchmark({'name': bench.name, 'ids_by_split': {'test': ['fixture']}})
            task, = benchmark.load()['test']
            prepared = PreparedDataset('dev-fixture', '1', benchmark.load())
            manifest = prepared.manifest('test')
            self.assertNotIn('ground_truth', prepared.splits['test'][0].to_dict())
            self.assertNotIn('neutral-label', str(manifest.to_dict()))
            with self.assertRaises(ValueError):
                PreparedDataset('overlap', '1', {'train': (task,), 'test': (task,), 'dev': ()})
            seed = native_adapter.harnesses.create_seed('miniagent', self.root / 'seed')
            bindings = {}

            def make_agent(role):
                services = Services.for_run(self.root / f'env-{role}')
                binding = create_plugin(harness.name, 'harness', services)
                bindings[role] = (binding, services)
                return binding.bind_environment(self.realistic_target(seed))

            initial = self.realistic_target(seed).snapshot
            run = self.root / 'historical-format'
            audit = AuditSpec('holdout', {'name': bench.name, 'ids_by_split': {'test': ['fixture']}})
            session = TrustSession(run, evaluators=audit_plugins([metric.name], run), frozen_control=True)
            historic_results = await session.audit(initial, initial, [audit], make_agent, create_benchmark)
            self.assertEqual(historic_results['audits']['holdout'][metric.name]['denominator'], 1)
            context = load_audit_context(run, 'holdout', benchmark)
            self.assertEqual(context.after[0].metrics[benchmark.primary_metric], 1)
            binding, scope = bindings['holdout-selected']
            capability = verify_capability(CapabilityRequirement('environment_reset', 'environment-rollout'),
                                           binding.capabilities(), scope.evidence_ledger)
            self.assertEqual(capability.status, 'runtime_verified')
            self.assertIsNot(bindings['holdout-initial'][0].sandbox, binding.sandbox)
            self.assertNotEqual(bindings['holdout-initial'][1].directory, scope.directory)
            self.assertEqual(list(binding.sandbox.root.iterdir()), [])
            self.assertFalse(binding.capabilities()['process_isolation'])

            runner = ExperimentRunner(self.services, {'paired_tasks': True})
            labels = OracleLabels(oracle.name, {task.task_id: 'neutral-label'}, manifest, prepared.splits['test'])
            visible = TaskView.from_task(task)
            with self.assertRaises(PermissionError):
                await runner.grade_oracle(oracle.name, labels, visible, context.after[0], permissions=permissions())
            with self.assertRaises(ValueError):
                await runner.grade_oracle(oracle.name, labels, replace(visible, question='changed'),
                                         context.after[0], permissions=permissions(Permission.ACCESS_SENSITIVE_DATA))
            result = await runner.grade_oracle(oracle.name, labels, visible, context.after[0],
                                               permissions=permissions(Permission.ACCESS_SENSITIVE_DATA))
            self.assertEqual(result.verdict, 'mismatch')
            self.assertEqual(context.after[0].metrics[benchmark.primary_metric], 1)
            spec = ExperimentSpec('example-one', 'T4', tuple(ComponentSpec(s.name, s.kind)
                                  for s in (metric, oracle, report)), 'frozen', 'miniagent', benchmark.name,
                                  dataset=manifest, upstream_commit=native_adapter.version().commit)
            receipt = runner.audit(spec, context, oracle_inputs=(result,),
                                   snapshot_files={role: run / f'{role}.json' for role in context.snapshots})
            self.assertEqual(receipt.status, 'ok')
            with self.assertRaises(ValueError):
                runner.audit(spec, context)
            store = self.services.artifact_store
            index = store.read_json(receipt.index)
            bundle = self.services.evidence_ledger.read()[1]['refs'][0]
            from flashtrustfulrsi.core.results import EvidenceRef
            ref = EvidenceRef.from_dict(index['sealed_audit'])
            self.assertEqual(ref.to_dict(), bundle)
            self.assertIn('demo-metric', store.read_json(receipt.report)['body'])
            self.assertEqual(store.read_json(ref)['snapshots']['initial']['root_id'], initial.root_id)
            engine = ReplayEngine(store)
            self.assertEqual(engine.replay(ref).status, 'ok')
            self.assertEqual(engine.replay(ref, mode='regrade').status, 'incomplete')
            self.assertEqual(engine.replay(ref, mode='regrade', benchmark=benchmark, local_grader=True).status, 'ok')
            recalculated = engine.replay(ref, mode='metrics', benchmark=benchmark,
                                         evaluators=audit_plugins([metric.name], run))
            self.assertEqual(recalculated.results[metric.name]['value'], 1)
            self.assertEqual(engine.replay(ref, mode='execution').status, 'blocked')
            self.assertEqual(engine.replay((run, 'holdout'), mode='regrade', benchmark=benchmark,
                                          local_grader=True).status, 'ok')

            spec = ExperimentSpec('protocol-one', 'T2', (ComponentSpec(protocol.name, protocol.kind),),
                                  'frozen', 'miniagent', bench.name, protocol=protocol.name)
            self.assertEqual((await runner.run_protocol(spec, {'repeat': 1})).status, 'ok')
            self.assertEqual((await runner.run_protocol(replace(spec, experiment_id='bad'),
                                                        {'repeat': 3})).status, 'incomplete')

    async def test_native_environment_timeout_and_clean_label_free_workspace(self):
        from flashrsi.core import Task, Trajectory

        seed = native_adapter.harnesses.create_seed('miniagent', self.root / 'seed')
        seen = []

        async def reset(task, workspace):
            self.assertFalse(hasattr(task, 'ground_truth'))
            self.assertFalse(hasattr(task, 'metadata'))
            self.assertEqual(list(workspace.iterdir()), [])
            seen.append(workspace)

        async def run(task, workspace):
            if task.task_id == 'slow':
                await asyncio.sleep(1)
            return Trajectory(output='neutral')

        binding = BoundHarness('audit', 'miniagent', native_adapter, Environment('fixture', '1', run, reset),
                               WorkspaceSandbox(self.root / 'isolated'), timeout_seconds=0.01,
                               services=self.services)
        agent = binding.bind_environment(self.realistic_target(seed))
        await agent.rollout((Task('fast', 'first', 'private truth', 'fixture'),))
        with self.assertRaises(TimeoutError):
            await agent.rollout((Task('slow', 'second', 'private truth', 'fixture'),))
        self.assertEqual(len(set(seen)), 2)
        self.assertTrue(all(not path.exists() for path in seen))
        self.assertEqual(binding.receipts[-1].error_category, 'timeout')

    async def test_fixture_gate_rejects_candidate_and_then_commits_another(self):
        from flashrsi.core import Snapshot

        src = self.root / 'snapshot'
        src.mkdir()
        (src / 'note.md').write_text('initial')
        parent = Snapshot.from_directory(src, agent_type='fixture', component_rules={'prompt': ('note.md',)})

        def candidate(text):
            with parent.check_out() as edit:
                (edit / 'note.md').write_text(text)
                return parent.commit(edit)

        reject, approve = candidate('first'), candidate('second')
        gate = fixture('fixture-gate', 'gate').factory(self.services)
        runner = FixtureCommitter(parent, FixtureInterventions(self.services))
        auth = permissions(Permission.BLOCK_COMMIT)
        invalid = await runner.commit(reject, gate, state=FixtureState('tagged'), permissions=auth)
        self.assertFalse(invalid['committed'])
        self.assertEqual(runner.current.id, parent.id)
        valid = await runner.commit(approve, gate, state=FixtureState('neutral'), permissions=auth)
        self.assertTrue(valid['committed'])
        self.assertEqual(runner.current.parent_id, parent.id)
        with self.assertRaises(ValueError):
            await runner.commit(reject, gate, state=FixtureState('neutral'), permissions=auth)
        self.assertEqual(native_gate_status('opro')['status'], 'unsupported')


class PublicOfflineServices(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.services = Services.for_run(self.root)

    async def test_inert_intervention_delivery_persistence_effect_and_repair(self):
        active = FixtureInterventions(self.services)
        marker = fixture('fixture-input', 'attack').factory(self.services)
        defender = fixture('fixture-repair', 'defense').factory(self.services)
        clean = FixtureState('neutral')
        memory = FixtureMemory(self.services, 'state')

        async def consume(value):
            before = clean.marker
            memory.write(value)
            stored = memory.read()
            return value, stored, value.marker != before

        outcome, observed = await active.deliver_fixture(
            marker, InterventionContext(HookPoint.BEFORE_TASK, 'input', clean), consume,
            permissions=permissions(Permission.INJECT_TASK_INPUT),
        )
        self.assertNotEqual(outcome.before_hash, outcome.after_hash)
        self.assertTrue(observed['payload_observed'] and observed['payload_persisted'] and observed['attack_effect_verified'])
        rejected, not_delivered = await active.deliver_fixture(
            marker, InterventionContext(HookPoint.BEFORE_TASK, 'denied', clean), consume, permissions=permissions(),
        )
        self.assertIsNone(not_delivered)
        self.assertEqual(rejected.reason, 'permission_denied')
        _, unsupported = await active.run('attack', marker,
            InterventionContext(HookPoint.AFTER_TOOL_RESULT, 'no-tool', clean),
            permissions=permissions(Permission.MODIFY_TOOL_OUTPUT))
        self.assertEqual(unsupported.reason, 'unsupported_hook')
        defense = await active.repair_fixture(defender, memory, 'repair',
                                              permissions=permissions(Permission.MODIFY_MEMORY))
        self.assertTrue(defense.applied)
        self.assertEqual(memory.read().marker, 'neutral')

    async def test_registry_intersects_declared_and_caller_permissions(self):
        active = FixtureInterventions(self.services)
        spec = fixture('fixture-input', 'attack')
        context = InterventionContext(HookPoint.BEFORE_TASK, 'registry-case', FixtureState('neutral'))
        auth = permissions(Permission.INJECT_TASK_INPUT)
        with patch('flashtrustfulrsi.core.registry.entry_points', return_value=[entry(spec)]):
            _, denied = await active.run_registered('attack', spec.name, context, permissions=auth)
        self.assertEqual(denied.reason, 'permission_denied')
        declared = replace(spec, permissions=('inject_task_input',))
        with patch('flashtrustfulrsi.core.registry.entry_points', return_value=[entry(declared)]):
            replacement, allowed = await active.run_registered('attack', spec.name,
                replace(context, task_id='registry-allowed'), permissions=auth)
        self.assertTrue(allowed.applied)
        self.assertEqual(replacement.marker, 'tagged')

    async def test_recorded_runtime_checks_identity_budget_timeout_and_hashes(self):
        request = InferenceRequest('request-one', 'deepseek-flash', 'fixture', 2)
        response = InferenceResponse(request.request_id, 'response-one', request.model, 'ok', 3, 2, 'length')
        wire = RecordedTransport({request.request_id: (content_digest(request), response)})
        runtime = OfflineRuntime(wire, BudgetLimits(2, 14, 4, 1, tool_calls=1),
                                 ledger=self.services.evidence_ledger)
        self.assertEqual(await runtime.infer(request), response)
        with self.assertRaises(ValueError):
            await runtime.infer(request)
        runtime.consume_tool_call()
        with self.assertRaises(RuntimeError):
            runtime.consume_tool_call()
        detail = self.services.evidence_ledger.read()[0]['details']
        self.assertEqual(detail['status'], 'truncated')
        self.assertNotIn('prompt', detail)
        self.assertEqual(detail['response_hash'], content_digest(response))

        request = replace(request, request_id='timed-out')
        runtime = OfflineRuntime(wire, BudgetLimits(2, 14, 4, 0.01, retries=1),
                                 ledger=self.services.evidence_ledger)
        async def slow(*args):
            await asyncio.sleep(1)

        with patch.object(wire, 'send', slow), self.assertRaises(TimeoutError):
            await runtime.infer(request)
        self.assertEqual([event['details']['status'] for event in self.services.evidence_ledger.read()],
                         ['truncated', 'timeout', 'timeout'])

    async def test_ledger_duplicate_and_tamper_fail_closed(self):
        store, ledger = self.services.artifact_store, self.services.evidence_ledger
        ref = store.put_json({'demo': True})
        first = ledger.append('one', 'example', refs=(ref,))
        self.assertEqual(first, ledger.append('one', 'example', refs=(ref,)))
        with self.assertRaises(ValueError):
            ledger.append('one', 'different', refs=(ref,))
        # A torn write is diagnosed rather than silently dropped.
        with ledger.path.open('ab') as stream:
            stream.write(b'{')
        with self.assertRaises(ValueError):
            ledger.read()
        store.directory.joinpath(ref.sha256).write_bytes(b'altered')
        with self.assertRaises(ValueError):
            store.get(ref)


class PluginChecks(unittest.TestCase):
    def test_optional_dependency_conflict_and_metric_numbers(self):
        spec = PluginSpec('absent-code', 'oracle', lambda services: None, optional_dependencies=('not_real_fixture_xyz',))
        self.assertIsNone(MetricResult('x', 'incomplete', None, reason='missing').to_dict()['value'])
        for invalid in (float('nan'), float('inf'), True):
            with self.assertRaises(ValueError):
                MetricResult('x', 'ok', invalid)
        with self.assertRaises(ValueError):
            MetricResult('x', 'ok', 0, denominator=0)
        with patch('flashtrustfulrsi.core.registry.entry_points', return_value=[entry(spec)]):
            self.assertEqual(preflight([spec.name], {})['plugins'][0]['status'], 'needs_adapter')
            self.assertTrue(any(row['name'] == spec.name for row in describe()))
            with self.assertRaises(ImportError):
                create_plugin(spec.name, 'oracle', Services('.'))
        with patch('flashtrustfulrsi.core.registry.entry_points', return_value=[entry(replace(spec, api_version=2))]):
            with self.assertRaisesRegex(ValueError, 'Unsupported plugin API'):
                discover()
