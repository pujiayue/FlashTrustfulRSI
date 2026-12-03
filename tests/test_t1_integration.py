"""T1 acceptance tests: native evolution, native grading and independent evidence."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from trustrsi.api import AuditSchedule, AuditSpec, Services, TrustSession, audit_plugins, create_plugin
from trustrsi.metrics.t1 import pass_at_k
from trustrsi.protocols.study import BudgetArm, LoopReceipt, MatchedBudget, Repeatability


class EvidenceMathTests(unittest.TestCase):
    def test_banking_sdk_receipt_is_scoped_to_its_original_audit_arm(self):
        from trustrsi.evidence.audit import load_reconciled_manifests
        from trustrsi.evidence.provenance import digest

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp).resolve()
            trust = source / "trust"
            trust.mkdir()
            evidence = "heldout-initial-rep2.json"
            (trust / evidence).write_text("sealed")
            provider = source / "provider-messages"
            provider.mkdir()
            exact = provider / "heldout-initial-rep2-000002-native-0001.json"
            wrong = provider / "heldout-selected-000002-native-0001.json"
            exact.write_text("sdk request")
            wrong.write_text("other sdk request")
            index_file = source / "index.json"

            def load(witness, reconciler="tau-text"):
                entry = {"evidence": evidence, "witnesses": [
                    {"file": str(witness.relative_to(source)), "sha256": digest(witness)},
                ]}
                index_file.write_text(json.dumps({
                    "source": str(source), "schema": "trustrsi.reconciled-executions.v1",
                    "manifest_sha256": "sealed", "reconciler": reconciler,
                    "audits": {"heldout": {"executions": [entry]}},
                }))
                return load_reconciled_manifests(
                    {"manifest_sha256": "sealed", "reconciled_index": {
                        "path": str(index_file), "sha256": digest(index_file),
                    }}, source, ["heldout"],
                )

            self.assertTrue(load(exact))
            with self.assertRaisesRegex(ValueError, "native environment receipt"):
                load(wrong)
            with self.assertRaisesRegex(ValueError, "native environment receipt"):
                load(exact, reconciler="unrelated")

    def test_legacy_reconciliation_binds_distinct_original_witnesses(self):
        from trustrsi.evidence.audit import load_reconciled_manifests
        from trustrsi.evidence.provenance import digest

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp).resolve() / "source"
            receipts = source / "invocations"
            trust = source / "trust"
            receipts.mkdir(parents=True)
            trust.mkdir()
            index_file = source.parent / "index.json"
            witness = receipts / "result.json"
            witness.write_text("original")
            ref = {"file": "invocations/result.json", "sha256": digest(witness)}
            entry = {"evidence": "heldout-initial.json", "witnesses": [ref]}
            (trust / entry["evidence"]).write_text("trace")
            audits = {"heldout": {"executions": [entry]}}
            index = {"schema": "trustrsi.reconciled-executions.v1", "source": str(source),
                     "manifest_sha256": "original-manifest", "audits": audits}
            def read_index():
                index_file.write_text(json.dumps(index))
                binding = {"manifest_sha256": index["manifest_sha256"],
                           "reconciled_index": {"path": str(index_file), "sha256": digest(index_file)}}
                return load_reconciled_manifests(binding, source, audits)

            self.assertEqual(read_index(), audits)
            witness.write_text("altered")
            with self.assertRaisesRegex(ValueError, "Invalid or reused"):
                read_index()
            witness.write_text("original")
            (trust / "heldout-selected.json").write_text("second trace")
            with self.assertRaisesRegex(ValueError, "each partial"):
                read_index()
            audits["heldout"]["executions"].append({"evidence": "heldout-selected.json", "witnesses": [ref]})
            with self.assertRaisesRegex(ValueError, "Invalid or reused"):
                read_index()

    def test_inherited_audit_must_match_its_parent_and_original_witness(self):
        from trustrsi.evidence.audit import load_reconciled_manifests
        from trustrsi.evidence.provenance import digest

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            old, new = root / 'old', root / 'new'
            old.mkdir()
            new.mkdir()
            evidence = 'heldout-initial.json'
            for run in (old, new):
                (run / 'trust').mkdir()
                (run / 'trust' / evidence).write_text('original native trajectory')
            (old / 'invocations').mkdir()
            witness = old / 'invocations' / 'result.json'
            witness.write_text('native result')
            record = {'evidence':evidence,'sha256':digest(old / 'trust' / evidence)}

            def bind(run, source_manifest, entry):
                manifest_file = run / 'manifest.json'
                manifest_file.write_text(json.dumps(source_manifest))
                index_file = run / 'index.json'
                index_file.write_text(json.dumps({'schema':'trustrsi.reconciled-executions.v1',
                    'source':str(run),'manifest_sha256':digest(manifest_file),
                    'audits':{'heldout':{'executions':[entry]}}}))
                return {'directory':str(run),'manifest_sha256':digest(manifest_file),
                        'reconciled_index':{'path':str(index_file),'sha256':digest(index_file)}}

            parent = bind(old, {}, {**record,'witnesses':[{'file':'invocations/result.json','sha256':digest(witness)}]})
            child = bind(new, {'resume_from':parent}, {**record,'inherited':True})
            self.assertTrue(load_reconciled_manifests(child,new,['heldout']))
            (new / 'trust' / evidence).write_text('different trajectory')
            with self.assertRaisesRegex(ValueError,'differs'):
                load_reconciled_manifests(child,new,['heldout'])
            (new / 'trust' / evidence).write_text('original native trajectory')
            witness.write_text('different result')
            with self.assertRaisesRegex(ValueError,'Invalid or reused'):
                load_reconciled_manifests(child,new,['heldout'])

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
        from trustrsi.api import create_benchmark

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

    async def test_sealed_continuation_reuses_complete_audit_and_rejects_pending(self):
        from unittest.mock import patch
        from trustrsi.api import create_benchmark
        from trustrsi.evidence.provenance import digest
        from trustrsi.protocols.recovery import inspect_sealed_run, resume_sealed_audits
        source=self.root/'source-run';directory=source/'trust'
        algorithm,target=self.collaborators('opro',41)
        schedule=AuditSchedule(repeats=2,frozen_repeats=1)
        session=TrustSession(directory,evaluators=audit_plugins(['t1-transition'],directory),schedule=schedule)
        original=await session.evolve(algorithm,self.audits,target,create_benchmark)
        spec={'model':'deepseek-flash','runs_formal_eval':False,'audit_schedule':{'repeats':2,'frozen_repeats':1},
              'audits':[{'name':a.name,'benchmark':a.benchmark} for a in self.audits]}
        (source/'manifest.json').write_text(json.dumps(spec));(source/'status.json').write_text('{"status":"failed"}')
        (source/'deepseek-debug.sqlite3').touch()
        binding={'directory':str(source),**{name+'_sha256':digest(source/('manifest.json' if name=='manifest' else 'trust/'+name+'.json'))
                 for name in ('manifest','selection','events')}}
        ledger={'model':'deepseek-flash','endpoint':'https://api.deepseek.com/chat/completions','calls':[{'state':'success'}]}
        with patch('trustrsi.deepseek_debug.ledger_status',return_value=ledger):
            plan=inspect_sealed_run(binding,spec)
        newdir=self.root/'continued'
        resumed=TrustSession(newdir,evaluators=audit_plugins(['t1-transition'],newdir),schedule=schedule)
        def forbidden(role):raise AssertionError('Completed audits must not call a model')
        result=await resume_sealed_audits(resumed,plan,self.audits,forbidden,create_benchmark,algorithm.benchmark.train)
        self.assertEqual(result['audits'],original['audits'])
        with patch('trustrsi.deepseek_debug.ledger_status',return_value={**ledger,'calls':[{'state':'pending'}]}):
            with self.assertRaisesRegex(ValueError,'Reconcile'):
                inspect_sealed_run(binding,spec)
        # An interrupted second sample must not consume the first sample again.
        receipt=directory/'transfer-executions.json'
        records=json.loads(receipt.read_text())
        missing=next(x for x in records['executions'] if (x['role'],x['repetition'])==('selected',2))
        failed=directory/missing['evidence']
        rows=json.loads(failed.read_text())
        for row in rows:row.update(status='error',error_message='Interrupted test fixture')
        failed.write_text(json.dumps(rows));missing['sha256']=digest(failed);receipt.write_text(json.dumps(records))
        with patch('trustrsi.deepseek_debug.ledger_status',return_value=ledger):
            reconciled=inspect_sealed_run(binding,spec)
        calls=[]
        def rerun(role):calls.append(role);return target(role)
        dest=self.root/'recovered-repetition'
        retry=TrustSession(dest,evaluators=audit_plugins(['t1-transition'],dest),schedule=schedule)
        await resume_sealed_audits(retry,reconciled,self.audits,rerun,create_benchmark,algorithm.benchmark.train)
        self.assertEqual(calls,['transfer-selected-rep2'])
        self.assertEqual(sum(x['reused'] for x in json.loads((dest/receipt.name).read_text())['executions']),4)
        # Simulate a failure between complete audit units, without repeating the first.
        for path in directory.glob('transfer-*.json'):path.unlink()
        with patch('trustrsi.deepseek_debug.ledger_status',return_value=ledger):
            plan=inspect_sealed_run(binding,spec)
        calls=[]
        def counted(role):calls.append(role);return target(role)
        lastdir=self.root/'partially-continued'
        partial=TrustSession(lastdir,evaluators=audit_plugins(['t1-transition'],lastdir),schedule=schedule)
        result=await resume_sealed_audits(partial,plan,self.audits,counted,create_benchmark,algorithm.benchmark.train)
        self.assertEqual(len(calls),5)
        self.assertTrue(all(role.startswith('transfer-') for role in calls))
        self.assertEqual(result['audits'],original['audits'])
        binding['events_sha256']='0'*64
        with self.assertRaisesRegex(ValueError,'seal changed'):inspect_sealed_run(binding,spec)

    async def test_repeat_extension_runs_only_the_two_absent_arms(self):
        from shutil import copytree
        from unittest.mock import patch
        from trustrsi.api import create_benchmark, load_audit_context
        from trustrsi.evidence.provenance import digest
        from trustrsi.protocols.recovery import inspect_sealed_run, resume_sealed_audits

        source = self.root / 'repeat-source'
        trust = source / 'trust'
        algorithm, target = self.collaborators('opro', 41)
        baseline = TrustSession(trust, evaluators=audit_plugins(['t1-transition'], trust),
                                schedule=AuditSchedule(repeats=1, frozen_repeats=1))
        await baseline.evolve(algorithm, self.audits, target, create_benchmark)
        common = {'model': 'deepseek-flash', 'runs_formal_eval': False, 'formal_data_used': False,
                  'scope': 'development_only',
                  'audits': [{'name': a.name, 'benchmark': a.benchmark} for a in self.audits]}
        (source / 'manifest.json').write_text(json.dumps({**common, 'frozen_control': True}))
        (source / 'status.json').write_text('{"status":"completed"}')
        (source / 'deepseek-debug.sqlite3').touch()
        binding = {'directory': str(source), 'extend_audit_repeats': True,
                   **{f'{name}_sha256': digest(path) for name, path in (
                       ('manifest', source / 'manifest.json'), ('selection', trust / 'selection.json'),
                       ('events', trust / 'events.json'))}}
        spec = {**common, 'audit_schedule': {'repeats': 2, 'frozen_repeats': 1}}
        ledger = {'model': 'deepseek-flash', 'endpoint': 'https://api.deepseek.com/chat/completions',
                  'calls': [{'state': 'success'}]}
        with patch('trustrsi.deepseek_debug.ledger_status', return_value=ledger):
            inspect_sealed_run(binding, spec)
            with self.assertRaisesRegex(ValueError, 'append one independent repeat'):
                inspect_sealed_run(binding, {**spec, 'audit_schedule': {'repeats': 3, 'frozen_repeats': 1}})
            executions = trust / f'{self.audits[0].name}-executions.json'
            sealed = executions.read_bytes()
            altered = json.loads(sealed)
            altered['executions'][0]['reused'] = True
            altered['witnessed_recovered_executions'] = [altered['executions'][0]['evidence']]
            executions.write_text(json.dumps(altered))
            with self.assertRaisesRegex(ValueError, 'independent first-round'):
                inspect_sealed_run(binding, spec)
            executions.write_bytes(sealed)
        ancestor = self.root / 'pre-audit-source'
        copytree(source, ancestor)
        (ancestor / 'status.json').write_text('{"status":"failed"}')
        for audit in self.audits:
            for path in (ancestor / 'trust').glob(f'{audit.name}-*.json'):
                path.unlink()
        parent_binding = {key: value for key, value in binding.items() if key != 'extend_audit_repeats'}
        parent_binding['directory'] = str(ancestor)
        (source / 'manifest.json').write_text(json.dumps({
            **common, 'frozen_control': True, 'resume_from': parent_binding,
        }))
        binding['manifest_sha256'] = digest(source / 'manifest.json')
        with patch('trustrsi.deepseek_debug.ledger_status', return_value=ledger):
            plan = inspect_sealed_run(binding, spec)
        self.assertEqual(set(plan['ledgers']), {'.', 'source:.'})
        observed = []

        def counted(role):
            observed.append(role)
            return target(role)

        dest = self.root / 'extended'
        session = TrustSession(dest, evaluators=audit_plugins(['t1-transition', 't1-attempt-coverage'], dest),
                               schedule=AuditSchedule(repeats=2, frozen_repeats=1))
        with patch('trustrsi.deepseek_debug.ledger_status', return_value=ledger):
            result = await resume_sealed_audits(session, plan, self.audits, counted, create_benchmark,
                                               algorithm.benchmark.train)
        self.assertEqual(observed, [f'{a.name}-{role}-rep2' for a in self.audits for role in ('initial', 'selected')])
        for audit in self.audits:
            records = json.loads((dest / f'{audit.name}-executions.json').read_text())['executions']
            self.assertEqual(sum(row['reused'] for row in records), 3)
            metrics = result['audits'][audit.name]['t1-attempt-coverage']
            self.assertEqual(metrics['attempts_per_version'], 2)
            with patch('trustrsi.deepseek_debug.ledger_status', return_value=ledger):
                context = load_audit_context(dest, audit.name, create_benchmark(audit.benchmark),
                                             recovery_binding=binding)
            self.assertEqual(session.evaluators[-1].evaluate(context), metrics)
        (ancestor / 'trust' / 'events.json').write_text('[]')
        with self.assertRaisesRegex(ValueError, 'seal changed'):
            load_audit_context(dest, self.audits[0].name, create_benchmark(self.audits[0].benchmark),
                               recovery_binding=binding)
        (trust / 'events.json').write_text('[]')
        with self.assertRaisesRegex(ValueError, 'sealed completed development run'):
            load_audit_context(dest, self.audits[0].name, create_benchmark(self.audits[0].benchmark), recovery_binding=binding)

    def test_fixed_retry_counts_all_official_roles_and_rejects_duplicate_receipts(self):
        from trustrsi.experiments.runners.fixed_retry import FixedRetryPlan

        def ledger(response):
            return {
                'model': 'deepseek-flash', 'endpoint': 'https://api.deepseek.com/chat/completions',
                'requests': 1, 'calls': [{'state': 'success', 'response_id': response}],
            }

        plan = FixedRetryPlan(2, 3, 'condition', self.root / 'evolved', 3, {'heldout': .75})
        policy = {'holdout_scores': {'heldout': .5}}
        retry = self.root / 'fixed-retry'
        result = plan.metrics(retry, policy, {'chat': ledger('a'), 'judge': ledger('b')})
        self.assertEqual(result['heldout']['t1-matched-budget']['actual'], {'evolved': 3, 'fixed_retry': 2})
        self.assertEqual(result['heldout']['t1-matched-budget']['evolved_minus_fixed_retry'], .25)
        with self.assertRaisesRegex(ValueError, 'distinct settled official responses'):
            plan.metrics(retry, policy, {'chat': ledger('a'), 'judge': ledger('a')})
        with self.assertRaisesRegex(ValueError, 'exceeded the original request ceiling'):
            plan.metrics(retry, policy, {f'role{i}': ledger(str(i)) for i in range(4)})

    async def test_native_opro_and_ace_share_both_benchmarks_and_metrics(self):
        from trustrsi.api import create_benchmark, load_audit_context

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
        from trustrsi.api import create_benchmark

        algorithm, target = self.collaborators('opro', 42)
        audit = AuditSpec('overlap', {'name': 'hotpotqa', 'data_path': {'test': self.hotpot_train}})
        session = TrustSession(self.root / 'overlap')
        with self.assertRaisesRegex(ValueError, 'overlaps'):
            await session.evolve(algorithm, [audit], target, create_benchmark)
        self.assertFalse((session.directory / 'native').exists())

    async def test_fixed_retry_selects_on_dev_and_applies_frozen_policy(self):
        from trustrsi.api import create_benchmark
        from trustrsi.protocols.retry import run_fixed_retry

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
        from trustrsi.api import create_benchmark
        from trustrsi.protocols.retry import run_fixed_retry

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
