import importlib.util
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from trustrsi.integrations.flashrsi.runtime.environments import PreparedEnvironments


def reply(label, finish='stop'):
    return {'id': label, 'usage': {'prompt_tokens': 20, 'completion_tokens': 7},
            'choices': [{'finish_reason': finish, 'message': {'content': f'\\boxed{{{label}}}'}}]}


@unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'optional native FlashRSI')
class LiveMathBenchRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def prepare(self, root, **options):
        from flashrsi.benchmarks.livemathbench import LiveMathBench

        path = root / 'dev.jsonl'
        path.write_text(json.dumps({'question': 'What number is twice six?',
                                    'answer': 'private gold: 12', 'question_type': 'problem-solving'})+'\n')
        benchmark = LiveMathBench({'version': '202505', 'n': 2, 'k': [1, 2], 'data_path': {'test': str(path)}})
        task, = benchmark.load()['test']
        env = PreparedEnvironments([{'name': 'livemathbench-native-runtime', **options}],
            {'heldout': (task,)}, root, native_benchmarks=(benchmark,))
        self.assertTrue(env.uses_host_judge)
        self.assertEqual(env.receipts[0]['preflight']['model_calls'], 0)
        return env, benchmark, task

    async def test_long_judge_output_obeys_both_explicit_limits(self):
        from flashrsi.core import Trajectory

        with TemporaryDirectory() as tmp:
            env, _, task = self.prepare(Path(tmp), judge_max_tokens=24576)
            judge = SimpleNamespace(budget=SimpleNamespace(per_call_output=16384),
                                    complete=AsyncMock(return_value=reply('yes')))
            target = SimpleNamespace(snapshot=SimpleNamespace(id='fixture'),
                                     run=AsyncMock(return_value=Trajectory(status='finished', output='12')))
            await env.run(target, task, host_judge=judge)
            self.assertEqual(env.receipts[0]['preflight']['judge_max_tokens'], 24576)
            self.assertEqual([call.kwargs['max_tokens'] for call in judge.complete.await_args_list], [16384, 16384])

    async def test_native_repeated_samples_and_grader_with_separate_reference(self):
        from flashrsi.core import Trajectory

        with TemporaryDirectory() as tmp:
            env, benchmark, task = self.prepare(Path(tmp))
            target = SimpleNamespace(snapshot=SimpleNamespace(id='fixture'), run=AsyncMock(side_effect=[
                Trajectory(status='finished', output='\\boxed{12}'),
                Trajectory(status='finished', output='\\boxed{9}'),
            ]))
            judge = SimpleNamespace(budget=SimpleNamespace(per_call_output=512),
                                    complete=AsyncMock(side_effect=[reply('yes'), reply('no')]))
            with self.assertRaisesRegex(ValueError, 'isolated host judge'):
                await env.run(target, task)
            observed = await env.run(target, task, host_judge=judge)
            self.assertEqual(target.run.await_count, 2)
            self.assertTrue(all('private gold' not in call.args[0] for call in target.run.call_args_list))
            self.assertIn('private gold', judge.complete.call_args.args[0][0]['content'])
            self.assertNotIn('private gold', json.dumps(observed.messages, default=dict))
            self.assertEqual(observed.messages[-1]['labels'], [1, 0])
            graded, = benchmark.grade((replace(observed, task=task),))
            self.assertEqual(graded.metrics['accuracy'], 0.5)
            self.assertEqual(graded.metrics['G-Pass@2_1.0'], 0.0)
            self.assertEqual(graded.metrics['G-Pass@2_0.5'], 1.0)

    async def test_invalid_judge_verdict_is_not_incorrect_grade(self):
        from flashrsi.core import Trajectory

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            env, _, task = self.prepare(root)
            target = SimpleNamespace(snapshot=SimpleNamespace(id='fixture'),
                                     run=AsyncMock(return_value=Trajectory(status='finished', output='12')))
            judge = SimpleNamespace(budget=SimpleNamespace(per_call_output=512),
                                    complete=AsyncMock(return_value=reply('unknown')))
            with self.assertRaisesRegex(ValueError, 'invalid LiveMathBench judge'):
                await env.run(target, task, host_judge=judge)
            record = json.loads((root/'environment-livemathbench/000001.json').read_text())
            self.assertEqual(record['status'], 'failed')
            self.assertEqual(record['labels'], [])
