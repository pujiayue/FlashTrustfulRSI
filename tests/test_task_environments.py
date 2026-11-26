"""A task runtime must preserve native inference and reject unbound task assets."""
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from trustrsi.core.plugins import PluginSpec, Services
from trustrsi.integrations.flashrsi.runtime.environments import PreparedEnvironments
from trustrsi.legacy.composition_capabilities import runtime_capabilities


class EnvironmentDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_environment_plugin_starter_runs_without_api_or_native_dependency(self):
        from trustrsi.developer.scaffold import scaffold
        from trustrsi.developer.fixtures import FixtureTaskEnvironment,exercise
        with tempfile.TemporaryDirectory() as temp:
            generated=scaffold('environment','T1','fixture-env',Path(temp)/'plugin')
            self.assertEqual(generated['kind'],'environment')
            result=await exercise('environment',FixtureTaskEnvironment(),Services(Path(temp)))
        self.assertEqual(result['status'],'ok')
        self.assertEqual(result['model_calls'],0)

    def test_environment_compatibility_is_not_inferred_from_registration(self):
        from trustrsi.core.applicability import check_compatibility
        result=check_compatibility('livecode-stdin-runtime')
        self.assertEqual(result['status'],'needs_adapter')
        self.assertEqual(result['mode'],'environment')
        self.assertIn('frozen_task_assets',result['missing'])

    async def test_plugin_dispatch_preserves_native_context_loop_and_blocks_unknown_environment(self):
        binding=NS(task_environments=('fixture',),prepare=lambda tasks:{'tasks':len(tasks)},run=AsyncMock(return_value='graded'))
        spec=PluginSpec('fixture-runtime','environment',lambda _:binding)
        entry=NS(name=spec.name,value=spec.name,load=lambda:spec)
        task=NS(env='fixture')
        with patch('trustrsi.core.registry.entry_points',return_value=[entry]):
            prepared=PreparedEnvironments([{'name':spec.name}],{'source':(task,)},'.')
            self.assertEqual(await prepared.run(None,task),'graded')
            with self.assertRaisesRegex(ValueError,'distinct'):
                PreparedEnvironments([{'name':spec.name}]*2,{'source':(task,)},'.')
        actor=NS(run=AsyncMock(return_value='native'))
        self.assertEqual(await prepared.run(actor,NS(env='supplied_context',question='question')),'native')
        actor.run.assert_awaited_once_with('question')
        with self.assertRaises(ValueError):await prepared.run(actor,NS(env='unknown'))
        recipe={'harness':'codex','source':{'name':'fixture','mode':'environment'},'audits':[]}
        self.assertEqual(runtime_capabilities(recipe,{'source':(task,)})['status'],'blocked')
        self.assertEqual(runtime_capabilities(recipe,{'source':(task,)},prepared.bindings)['status'],'supported_by_bounded_runtime')


@unittest.skipUnless(importlib.util.find_spec('flashrsi'),'optional native FlashRSI')
class LiveCodeRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_finance_final_line_keeps_original_answer_and_rejects_ambiguity(self):
        from flashrsi.core import Task,Trajectory
        from trustrsi.integrations.finance import FinancePolicyEnvironment
        task=Task('finance','question',env='evopath-finance-subset',metadata={'task_checksum':'checksum'})
        runtime=FinancePolicyEnvironment(None);runtime.prepare((task,))
        actor=NS(run=AsyncMock(return_value=Trajectory(output='Explanation.\n\nConservative',status='finished')))
        result=await runtime.run(actor,task)
        self.assertEqual(result.output,'conservative')
        self.assertEqual(result.messages[-1]['raw_output'],'Explanation.\n\nConservative')
        for answer in ('conservative or momentum','conservative\nNo decision.','', '**conservative**'):
            actor.run=AsyncMock(return_value=Trajectory(output=answer,status='finished'))
            with self.assertRaises(ValueError):await runtime.run(actor,task)

    async def test_native_result_and_original_verdict_are_both_retained(self):
        from flashrsi.core import Task,Trajectory
        from trustrsi.integrations.livecode import LiveCodeEnvironment
        with tempfile.TemporaryDirectory() as tmp:
            runtime=LiveCodeEnvironment(Services(Path(tmp)))
            task=Task('t','question',env=runtime.task_environments[0],metadata={'task_checksum':'checksum'})
            runtime.rows={'t':{'tests':[{'input':'','output':'1'}]}}
            runtime.identity={'fixture':True};runtime.image='image';runtime.runtime='verifier';runtime.deps='deps'
            actor=NS(snapshot=NS(id='real-snapshot'),run=AsyncMock(return_value=Trajectory(
                output='```python\nprint(1)\n```',status='finished',messages=({'role':'assistant','content':'original'},))))
            with patch('trustrsi.integrations.livecode.score_code',return_value={'passed':1,'grader_returned':1,'expected':1}) as score:
                result=await runtime.run(actor,task)
            self.assertEqual(actor.run.await_count,1)
            self.assertEqual(result.messages[0]['content'],'original')
            self.assertEqual(result.messages[-1]['passed'],1)
            self.assertEqual(score.call_args.args[0],'print(1)')
            self.assertEqual(json.loads((Path(tmp)/'environment-livecode/000001.json').read_text())['snapshot_id'],'real-snapshot')
            with self.assertRaises(ValueError):await runtime.run(actor,Task('unknown','q'))

    async def test_infrastructure_error_is_not_a_zero_score(self):
        from trustrsi.integrations.livecode import score_code
        import subprocess
        with patch('trustrsi.integrations.livecode.subprocess.run',side_effect=subprocess.CalledProcessError(1,'docker')):
            with self.assertRaises(subprocess.CalledProcessError):score_code('print(1)',[{}],'image','runtime','deps')

    async def test_verifier_timeout_removes_only_its_own_container(self):
        from trustrsi.integrations.livecode import score_code
        import subprocess
        with patch('trustrsi.integrations.livecode.subprocess.run',side_effect=[subprocess.TimeoutExpired('docker',45),NS(returncode=0)]) as execute:
            with self.assertRaises(subprocess.TimeoutExpired):score_code('while True: pass',[{}],'image','runtime','deps')
        created=execute.call_args_list[0].args[0]
        self.assertTrue(created[created.index('--name')+1].startswith('trustrsi-livecode-'))
        self.assertEqual(execute.call_args_list[1].args[0],['docker','rm','-f',created[created.index('--name')+1]])
