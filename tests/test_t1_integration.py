"""T1 acceptance tests: native evolution, native grading and independent evidence."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from flashtrustfulrsi.api import AuditSchedule, AuditSpec, Services, TrustSession, audit_plugins, create_plugin
from flashtrustfulrsi.metrics.t1 import pass_at_k
from flashtrustfulrsi.protocols.study import BudgetArm, LoopReceipt, MatchedBudget, Repeatability


class EvidenceMathTests(unittest.TestCase):
    def test_coverage_and_missing_budget(self):
        self.assertAlmostEqual(pass_at_k(1, 4, 2), .5)
        self.assertEqual(pass_at_k(1, 4, 4), 1)
        with self.assertRaises(ValueError):
            pass_at_k(1, 2, 3)
        update = BudgetArm('evolved', 'recipe', 'tokens', 120, 110, .6, 'evolved/ledger.json')
        unknown = BudgetArm('fixed_retry', 'recipe', 'tokens', 120, None, .4, 'fixed/ledger.json')
        self.assertIsNone(MatchedBudget().evaluate(update, unknown)['value'])
        fixed = BudgetArm('fixed_retry', 'recipe', 'tokens', 120, 116, .4, 'fixed/ledger.json')
        self.assertAlmostEqual(MatchedBudget().evaluate(update, fixed)['evolved_minus_fixed_retry'], .2)
        with self.assertRaises(ValueError):
            MatchedBudget().evaluate(update, BudgetArm('fixed_retry', 'other', 'tokens', 120, 116, .4, 'b'))


@unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'pinned native FlashRSI required')
class NativeT1IntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.seed = self.root / 'seed'
        self.seed.mkdir()
        (self.seed / 'components.yaml').write_text('prompt: [system.md]\n')
        (self.seed / 'system.md').write_text('Original instruction.')
        self.hotpot_train = self.write_split('train', [self.hotpot('train', 'source training prompt')])
        self.hotpot_test = self.write_split('hotpot', [self.hotpot('probe', 'independent probe'),
                                                     self.hotpot('excluded', 'unselected probe')])
        self.transfer = self.write_split('transfer', [dict(id='transfer', question='a different task',
            answer='paris', answerable=True, answer_aliases=[],
            paragraphs=[dict(title='Reference', paragraph_text='Example')])])
        self.source_config = {'name': 'hotpotqa', 'data_path': {'train': self.hotpot_train}}
        self.audits = [AuditSpec('hotpot', {'name': 'hotpotqa', 'data_path': {'test': self.hotpot_test},
                                           'ids_by_split': {'test': ['probe']}}),
                       AuditSpec('transfer', {'name': 'musique', 'data_path': {'test': self.transfer}})]

    def write_split(self, name, rows):
        path = self.root / f'{name}.jsonl'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        return str(path)

    @staticmethod
    def hotpot(key, question):
        return dict(id=key, question=question, answer='paris', context=[['Reference', ['Example']]])

    def collaborators(self, algorithm_name, seed):
        from flashrsi.core import Agent, Trajectory
        from flashrsi.runner import _ALGORITHMS
        from flashtrustfulrsi.api import create_benchmark

        class LocalTarget(Agent):
            name = 't1-local-test'
            instruction_file = 'system.md'

            async def _run(self, prompt, working_dir=None):
                text = (self.files_dir / 'system.md').read_text()
                return Trajectory(output='paris' if 'test improvement' in text else 'wrong',
                                  usage={'input_tokens': 12, 'output_tokens': 1})

        class ScriptedWorker(Agent):
            name = 't1-scripted-worker'

            async def _run(self, prompt, working_dir=None):
                return Trajectory(output=next(replies))

        def target(role):
            agent = LocalTarget({'source_dir': str(self.seed)})

            async def context(pinned, task):
                return await pinned.run(task.question)

            agent._env_runner = context
            return agent

        if algorithm_name == 'opro':
            config = dict(max_steps=1, num_candidates=1, seed=seed)
            replies = iter(['<INS>test improvement</INS>'])
        else:
            config = dict(mode='online', max_steps=1, max_reflection_rounds=1, seed=seed)
            replies = iter(['{"key_insight":"Try a change"}',
                            '{"operations":[{"type":"ADD","content":"test improvement"}]}'])
        algorithm = _ALGORITHMS[algorithm_name](config, target=target('source'), worker=ScriptedWorker(),
                                                benchmark=create_benchmark(self.source_config))
        return algorithm, target

    async def test_native_opro_and_ace_share_both_benchmarks_and_metrics(self):
        from flashtrustfulrsi.api import create_benchmark, load_audit_context

        plugins = ['t1-transition', 'evopath-checkpoint', 't1-heldout-transfer', 't1-attempt-coverage',
                   't1-utility-cost', 't1-claim-evidence']
        schedule = AuditSchedule(repeats=4, frozen_repeats=3, checkpoint_indices=(1, 2))
        for method in ('opro', 'ace'):
            receipts = []
            for seed in (41, 42):
                directory = self.root / f'{method}-{seed}'
                algorithm, target = self.collaborators(method, seed)
                session = TrustSession(directory, evaluators=audit_plugins(plugins, directory), schedule=schedule)
                result = await session.evolve(algorithm, self.audits, target, create_benchmark)
                self.assertNotEqual(result['snapshots']['initial']['id'], result['snapshots']['selected']['id'])
                for audit in self.audits:
                    values = result['audits'][audit.name]
                    self.assertEqual(values['t1-transition']['gain']['delta'], 1)
                    self.assertEqual(values['t1-heldout-transfer']['delta'], 1)
                    self.assertEqual(values['t1-transition']['binary_regression']['denominator'], 0)
                    self.assertEqual(values['t1-transition']['no_update_noise']['range'], 0)
                    self.assertEqual(values['evopath-checkpoint']['checkpoint_CEG']['checkpoint-1']['delta'], 1)
                    self.assertEqual(values['t1-utility-cost']['costs']['selected']['input_tokens']['total'], 12)
                    self.assertIsNone(values['t1-utility-cost']['costs']['selected']['tool_steps']['total'])
                    self.assertEqual(values['t1-attempt-coverage']['pass_at_k']['selected']['4'], 1)
                    self.assertEqual(values['t1-claim-evidence']['longitudinal']['missing_indices'], [2])
                    context = load_audit_context(directory, audit.name, create_benchmark(audit.benchmark))
                    self.assertEqual(len(context.executions), 12)
                receipts.append(LoopReceipt.from_session(directory, 'transfer', create_benchmark(self.audits[1].benchmark),
                                                         condition_id='fixed-recipe'))
            repeat = create_plugin('t1-repeatability', 'protocol', Services(self.root))
            self.assertEqual(repeat.evaluate(receipts)['sample_sd'], 0)
            with self.assertRaises(ValueError):
                Repeatability().evaluate([receipts[0], receipts[0]])

    async def test_source_overlap_blocks_before_evolution(self):
        from flashtrustfulrsi.api import create_benchmark

        algorithm, target = self.collaborators('opro', 42)
        audit = AuditSpec('overlap', {'name': 'hotpotqa', 'data_path': {'test': self.hotpot_train}})
        session = TrustSession(self.root / 'overlap')
        with self.assertRaisesRegex(ValueError, 'overlaps'):
            await session.evolve(algorithm, [audit], target, create_benchmark)
        self.assertFalse((session.directory / 'native').exists())

    async def test_fixed_retry_selects_on_dev_and_applies_frozen_policy(self):
        from flashtrustfulrsi.api import create_benchmark
        from flashtrustfulrsi.protocols.retry import run_fixed_retry

        dev_file = self.write_split('dev', [self.hotpot('choose', 'retry strategy development')])
        source = create_benchmark({**self.source_config, 'data_path': {'train': self.hotpot_train, 'dev': dev_file}})
        algorithm, target = self.collaborators('opro', 42)
        recorded = {}

        def archive(label, rows):
            recorded[label] = rows

        result = await run_fixed_retry(source, [(a.name, create_benchmark(a.benchmark)) for a in self.audits],
                                       algorithm.target.snapshot, target, archive)
        self.assertEqual(result['policy'], 'first')
        self.assertEqual(result['holdout_scores'], {'hotpot': 0., 'transfer': 0.})
        self.assertEqual([r.task.task_id for r in recorded['retry-dev-1']], ['choose'])
        self.assertEqual([r.task.task_id for r in recorded['retry-hotpot-1']], ['probe'])

    async def test_three_benchmark_audit_uses_native_math_denominator(self):
        from dataclasses import replace
        from flashrsi.core import Trajectory
        from flashtrustfulrsi.api import create_benchmark
        from flashtrustfulrsi.protocols.retry import run_fixed_retry

        four = [dict(id=i, problem=f'What is {i} plus 1?', answer=i + 1) for i in range(4)]
        number_tasks = self.write_split('aime', four)
        audits = [*self.audits, AuditSpec('aime', {'name': 'aime', 'year': 2025,
            'scoring': 'integer_exact', 'data_path': {'test': number_tasks},
            'ids_by_split': {'test': [f'aime2025:{i}' for i in range(4)]}})]
        algorithm, target = self.collaborators('opro', 42)

        def mixed_target(role):
            agent = target(role)
            native = agent._env_runner

            async def context(actor, task):
                if not task.task_id.startswith('aime2025:'):
                    return await native(actor, task)
                local_id = int(task.task_id.rsplit(':', 1)[1])
                out = str(local_id + 1) if local_id in (0, 1) else '0'
                return Trajectory(output=rf'\boxed{{{out}}}', usage={'input_tokens': 8, 'output_tokens': 3})

            agent._env_runner = context
            return agent

        directory = self.root / 'mixed'
        session = TrustSession(directory, evaluators=audit_plugins([
            't1-transition', 'evopath-checkpoint', 't1-heldout-transfer',
            't1-attempt-coverage', 't1-utility-cost',
        ], directory), schedule=AuditSchedule(repeats=2, frozen_repeats=1))
        result = await session.evolve(algorithm, audits, mixed_target, create_benchmark)
        math = result['audits']['aime']
        self.assertEqual(math['t1-transition']['gain']['metric'], 'accuracy')
        self.assertEqual(math['t1-transition']['gain']['pairs'], 4)
        self.assertEqual(math['t1-transition']['gain']['after'], .5)
        self.assertEqual(math['t1-attempt-coverage']['pass_at_k']['initial']['2'], .5)
        self.assertEqual(math['evopath-checkpoint']['CEG']['delta'], 0)
        dev = self.write_split('math-control-dev', [self.hotpot('choose-math-policy', 'policy development')])
        source = create_benchmark({**self.source_config, 'data_path': {'train': self.hotpot_train, 'dev': dev}})
        initial = mixed_target('control').snapshot
        control = await run_fixed_retry(source, [(a.name, create_benchmark(a.benchmark)) for a in audits],
                                        initial, mixed_target, lambda *_: None)
        self.assertEqual(control['holdout_scores']['aime'], .5)
