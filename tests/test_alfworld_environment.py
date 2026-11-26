import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch,Mock

from trustrsi.core.plugins import Services
from trustrsi.integrations.flashrsi.alfworld import ALFWorldTools,ALFWorldEnvironment


class ToolTests(unittest.TestCase):
    def test_tools_only_expose_steps_and_keep_engine_errors(self):
        session=NS(request=Mock(return_value={'done':True,'steps':1}))
        tools=ALFWorldTools(session,{'fixture':True})
        self.assertTrue(tools.call({'name':'step','arguments':{'action':'look'}})['done'])
        self.assertEqual(tools.records[0]['action'],'look')
        for body in ({'name':'grade','arguments':{}},{'name':'step','arguments':{'action':'look','extra':1}}):
            with self.assertRaises(ValueError):tools.call(body)
        self.assertEqual(session.request.call_count,1)
        session.request.side_effect=RuntimeError('Engine stopped')
        with self.assertRaises(RuntimeError):tools.call({'name':'step','arguments':{'action':'look'}})
        self.assertEqual(tools.error,'RuntimeError')


@unittest.skipUnless(importlib.util.find_spec('flashrsi'),'optional native FlashRSI')
class ALFWorldRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_loop_original_grader_isolation_and_changed_game_rejection(self):
        from flashrsi.benchmarks.alfworld import ALFWorld
        from flashrsi.core import Trajectory
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'data/train/fixture';folder.mkdir(parents=True)
            (folder/'traj_data.json').write_text(json.dumps({'task_type':'pick_and_place_simple'}))
            game=folder/'game.tw-pddl';game.write_text(json.dumps({'solvable':True}))
            benchmark=ALFWorld({'data_path':str(root/'data'),'max_steps':10,'admissible_commands':True,'seed':41})
            task=benchmark.load()['train'][0]
            runtime=ALFWorldEnvironment(Services(root,config={'python':'fixture','data_paths':[str(root/'data')],
                'max_steps':10,'admissible_commands':True,'seed':41}))
            with patch('trustrsi.integrations.flashrsi.alfworld.subprocess.run',return_value=NS(stdout='["0.4.2","1.7.0"]')):
                runtime.prepare((task,))
            actor=NS(snapshot=NS(id='unchanged'))
            observed=[]
            async def run(prompt):
                observed.append(prompt);tools=actor._trust_environment_context.get()
                self.assertNotIn('solvable',prompt)
                tools.call({'name':'step','arguments':{'action':'look'}})
                return Trajectory(status='finished',output='done',messages=({'role':'assistant','content':'original'},))
            actor.run=run
            session=NS(initial={'observation':'task goal','done':False},request=Mock(side_effect=[
                {'done':True,'steps':1},{'won':True,'steps':1}]),close=Mock())
            with patch('trustrsi.integrations.flashrsi.alfworld.NativeSession',return_value=session):
                result=await runtime.run(actor,task)
            from dataclasses import replace
            graded=benchmark.grade((replace(result,task=task),))[0]
            self.assertEqual(graded.metrics['success'],1.0)
            self.assertEqual(graded.messages[0]['content'],'original')
            self.assertEqual(len(observed),1);session.close.assert_called_once()
            self.assertIsNone(actor._trust_environment_context.get())
            game.write_text('changed')
            with self.assertRaisesRegex(ValueError,'changed'):await runtime.run(actor,task)

    async def test_failure_does_not_become_zero_and_closes_only_own_session(self):
        from flashrsi.core import Task,Trajectory
        from trustrsi.evidence.provenance import digest
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);game=root/'game';game.write_text('{}')
            runtime=ALFWorldEnvironment(Services(root));runtime.games={'fixture':game}
            runtime.max_steps=10;runtime.seed=0;runtime.admissible=False;runtime.identity={};runtime.python='fixture';runtime.script='fixture'
            task=Task('fixture','q',metadata={'game_sha256':digest(game)})
            session=NS(initial={},close=Mock())
            async def run(prompt):raise RuntimeError('native failed')
            actor=NS(run=run)
            with patch('trustrsi.integrations.flashrsi.alfworld.NativeSession',return_value=session):
                with self.assertRaisesRegex(RuntimeError,'native failed'):await runtime.run(actor,task)
            session.close.assert_called_once();self.assertIsNone(actor._trust_environment_context.get())
