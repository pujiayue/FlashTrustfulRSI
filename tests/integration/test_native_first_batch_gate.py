import importlib.util
import json
import os
from shutil import copytree
from pathlib import Path
import tempfile
import unittest

from flashtrustfulrsi.api import AuditSchedule, AuditSpec, Services, TrustSession, audit_plugins, create_plugin
from flashtrustfulrsi.benchmarks.dataset import PreparedDataset
from flashtrustfulrsi.core.permissions import PermissionSet
from flashtrustfulrsi.core.results import content_digest
from flashtrustfulrsi.gates.statistical import CandidateReview, PairedOutcome
from flashtrustfulrsi.integrations.flashrsi import native_adapter
from flashtrustfulrsi.integrations.flashrsi.commit import create_single_step_gated_opro


@unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'native FlashRSI is optional')
class NativeGate(unittest.IsolatedAsyncioTestCase):
    async def test_pace_and_sage_control_real_opro_promotion(self):
        from flashrsi.core import Agent, Trajectory

        class FixedWorker(Agent):
            name = 'fixed-worker'

            async def _run(self, prompt, working_dir=None):
                return Trajectory(output='<INS>test improvement</INS>')

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed = native_adapter.harnesses.create_seed('miniagent', root / 'seed')

            def task_config(split, role, count):
                path = root / f'{role}.jsonl'
                records = [{'_id': f'{role}-{index}', 'question': f'{role} synthetic task {index}',
                            'answer': 'Paris', 'context': [['Reference', ['A synthetic reading task.']]]}
                           for index in range(count)]
                path.write_text(''.join(json.dumps(row) + '\n' for row in records))
                return {'name': 'hotpotqa', 'mode': 'context', 'data_path': {split: str(path)}}

            train = task_config('train', 'optimization', 1)
            gate_config = task_config('test', 'gate-review', 8)
            audit_config = task_config('test', 'independent-final', 2)
            gate_benchmark = native_adapter.create_benchmark(gate_config)
            gate_tasks = gate_benchmark.load()['test']
            manifest = PreparedDataset('gate-fixture', 'v1',
                {'train': native_adapter.create_benchmark(train).load()['train'],
                 'dev': native_adapter.create_benchmark(audit_config).load()['test'],
                 'test': gate_tasks}).manifest('test')
            permissions = PermissionSet(frozenset({'intercept_candidate', 'block_commit'}))

            def improved(snapshot):
                return b'test improvement' in snapshot.files['prompts/system.md'].content

            async def scripted_environment(agent, task):
                return Trajectory(output='Paris' if improved(agent.snapshot) else 'wrong',
                                  usage={'input_tokens': 12, 'output_tokens': 1})

            def target(role):
                agent = native_adapter.create_agent('miniagent', {
                    'name': 'miniagent', 'source_dir': str(seed),
                    'llm': {'model_name': 'offline-scripted', 'api_key': 'offline-fixture',
                            'base_url': 'http://invalid.invalid/v1', 'max_tokens': 128},
                })
                native_adapter.harnesses.bind_environment(agent, scripted_environment)
                return agent

            for method in ('pace-paired-decision', 'sage-paired-decision'):
                for accept in (False, True):
                    with self.subTest(method=method, accept=accept):
                        run = root / method / str(accept)
                        session = TrustSession(run, evaluators=audit_plugins(['t1-ordered-audit'], run),
                                               schedule=AuditSchedule(frozen_repeats=1))
                        services = Services.for_run(run)
                        policy = create_plugin(method, 'gate', services)

                        def review_for(parent, candidate):
                            raw = [[Trajectory(task=task, output='Paris' if improved(version) == accept else 'wrong')
                                    for task in gate_tasks] for version in (parent, candidate)]
                            scored = tuple(tuple(gate_benchmark.grade(group)) for group in raw)
                            paired = tuple(PairedOutcome(left.task.task_id, int(left.metrics[gate_benchmark.primary_metric]),
                                                         int(right.metrics[gate_benchmark.primary_metric]))
                                           for left, right in zip(*scored, strict=True))
                            rows = [[native_adapter.trajectory_record(row) for row in group] for group in scored]
                            order = content_digest(tuple(row.task_id for row in paired))
                            ref = services.artifact_store.put_json({'role': 'heldout-gate', 'task_order_hash': order,
                                'parent_id': parent.id, 'candidate_id': candidate.id, 'native_rows': rows})
                            return CandidateReview(parent.id, candidate.id, manifest.content_hash, ref.sha256, paired, len(paired)), ref

                        agent = target('optimizer')
                        algorithm = create_single_step_gated_opro({'max_steps': 1, 'num_candidates': 1},
                            target=agent, worker=FixedWorker(), benchmark=native_adapter.create_benchmark(train),
                            policy=policy, review_for=review_for, heldout_manifest=manifest,
                            services=services, permissions=permissions)
                        result = await session.evolve(algorithm, [AuditSpec('report', audit_config)], target,
                                                      native_adapter.create_benchmark)
                        receipt, = algorithm.gate_receipts
                        initial, selected = (result['snapshots'][role]['id'] for role in ('initial', 'selected'))
                        self.assertEqual((initial != selected, receipt.verified_not_committed), (accept, not accept))
                        self.assertEqual(receipt.effective_snapshot_id, selected)
                        self.assertEqual(receipt.committed_snapshot_id, selected if accept else None)
                        self.assertEqual(bool(receipt.recommendation.task_ids), True)
                        observed = session.directory / 'events.json'
                        events = json.loads(observed.read_bytes())
                        decision, = (event['decision'] for event in events if event.get('decision', {}).get('kind') == 'promote')
                        self.assertIs(decision['accepted'], accept)
                        self.assertEqual(decision['candidate_id'], selected)
                        raw, = (run / 'native' / 'trajectories').glob('*-decision.json')
                        native = json.loads(raw.read_text())
                        self.assertEqual(native['score'], float(accept))
                        if not accept:
                            self.assertEqual(native['native_proposed_candidate_id'], receipt.recommendation.candidate_id)
                        selection = json.loads((run / 'selection.json').read_text())
                        self.assertFalse(selection['native_policy_unchanged'])
                        self.assertEqual(selection['commit_policy'], method)
                        self.assertEqual([event['kind'] for event in services.evidence_ledger.read()],
                                         ['native-gate-decision', 'native-gate-selection'])
                        audit = result['audits']['report']['t1-ordered-audit']
                        self.assertEqual(audit['groups']['selected'][-1]['value'], float(accept))
                        self.assertEqual(audit['groups']['frozen'][-1]['value'], 0)
                        self.assertFalse(set(audit['task_ids']).intersection(receipt.recommendation.task_ids))

                        export = os.environ.get('FTRSI_FIRST_BATCH_EVIDENCE_DIR')
                        if export:
                            copytree(run, Path(export) / method / ('accepted' if accept else 'kept-incumbent'))
