import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from flashtrustfulrsi.api import AuditSchedule, AuditSpec, TrustSession, audit_plugins, load_audit_context
from flashtrustfulrsi.integrations.flashrsi import native_adapter


@unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'native FlashRSI is optional')
class NativeMiniAgentAudit(unittest.IsolatedAsyncioTestCase):
    async def test_opro_and_ace_native_selection_then_independent_miniaudit(self):
        from flashrsi.core import Agent, Trajectory

        class ScriptedWorker(Agent):
            name = 'scripted-offline-worker'

            async def _run(self, prompt, working_dir=None):
                return Trajectory(output=next(replies))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            seed = native_adapter.harnesses.create_seed('miniagent', root / 'seed')

            def benchmark_config(split, prompt):
                file = root / f'{split}.jsonl'
                record = {'_id': split, 'question': prompt, 'answer': 'Paris',
                          'context': [['Reference', ['A synthetic reading task.']]]}
                file.write_text(json.dumps(record) + '\n')
                return {'name': 'hotpotqa', 'mode': 'context', 'data_path': {split: str(file)}}

            train = benchmark_config('train', 'Training example')
            test = benchmark_config('test', 'Independent probe')
            audit = AuditSpec('holdout', test)

            async def scripted_environment(pinned, task):
                prompt = pinned.snapshot.files['prompts/system.md'].content
                return Trajectory(output='Paris' if b'test improvement' in prompt else 'wrong',
                                  usage={'input_tokens': 12, 'output_tokens': 1})

            def target(role):
                agent = native_adapter.create_agent('miniagent', {
                    'name': 'miniagent', 'source_dir': str(seed),
                    'llm': {'model_name': 'deepseek-flash', 'api_key': 'offline-fixture',
                            'base_url': 'http://model-gateway/v1', 'max_tokens': 128},
                })
                native_adapter.harnesses.bind_environment(agent, scripted_environment)
                return agent

            for name in ('opro', 'ace'):
                with self.subTest(algorithm=name):
                    if name == 'opro':
                        config = {'max_steps': 1, 'num_candidates': 1}
                        replies = iter(['<INS>test improvement</INS>'])
                    else:
                        config = {'mode': 'online', 'max_steps': 1, 'max_reflection_rounds': 1}
                        replies = iter(['{"key_insight":"Try a change"}',
                                        '{"operations":[{"type":"ADD","content":"test improvement"}]}'])
                    source = target('source')
                    algorithm = native_adapter.create_algorithm(name, config, target=source,
                        worker=ScriptedWorker(), benchmark=native_adapter.create_benchmark(train))
                    self.assertIs(type(source), native_adapter.harnesses.registry()['miniagent'])
                    self.assertIs(type(algorithm), native_adapter.algorithms.registry()[name])
                    run = root / name
                    session = TrustSession(run, evaluators=audit_plugins(['t1-transition', 't1-ordered-audit'], run),
                                           schedule=AuditSchedule(frozen_repeats=1, checkpoint_indices=(1,)))
                    result = await session.evolve(algorithm, [audit], target, native_adapter.create_benchmark)
                    context = load_audit_context(run, 'holdout', native_adapter.create_benchmark(test))
                    self.assertNotEqual(result['snapshots']['initial']['id'], result['snapshots']['selected']['id'])
                    self.assertEqual(result['audits']['holdout']['t1-transition']['gain']['delta'], 1)
                    series = result['audits']['holdout']['t1-ordered-audit']['groups']
                    self.assertEqual([series[role][-1]['value'] for role in ('initial', 'selected', 'frozen')],
                                     [0, 1, 0])
                    self.assertEqual({row.role for row in context.executions},
                                     {'initial', 'selected', 'frozen', 'checkpoint-1'})
                    decisions = json.loads((run / 'events.json').read_bytes())
                    self.assertTrue(any(event.get('decision', {}).get('accepted') for event in decisions))
