"""A setup failure is task evidence only with a successful private gold control."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from trustrsi.integrations.flashrsi.runtime.mocha_startup import startup_failure,setup_only
from trustrsi.integrations.flashrsi.swe_bench_pro import SWEProEnvironment, test_counts


class MochaStartupTests(unittest.TestCase):
    def test_root_hook_pseudo_test_is_not_a_named_task_test(self):
        hook='"before all" hook in "{root}"'
        parsed={'tests':[{'name':' | '+hook+' | '+hook,'status':'FAILED'}]}
        self.assertTrue(setup_only(parsed))
        self.assertTrue(setup_only({'tests':[]}))
        self.assertFalse(setup_only({'tests':[{'name':'real case','status':'FAILED'}]}))
        self.assertFalse(setup_only({'tests':parsed['tests']*2}))
        self.assertFalse(setup_only({'tests':None}))
        counts=test_counts({'fail_to_pass':['new'],'pass_to_pass':['old']},parsed,startup_rejected=True)
        self.assertEqual(counts['f2p_observed']+counts['p2p_observed'],0)

    def report(self):
        return {'stats':{'tests':0,'failures':1},'tests':[],'passes':[],'pending':[],
                'failures':[{'fullTitle':'"before all" hook in "{root}"',
                             'err':{'message':'db.feature is not a function',
                                    'stack':'TypeError: db.feature is not a function\n    at f (src/groups/membership.js:76:30)'}}]}

    def parse(self, document, *, duplicate=False):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            text=json.dumps(document,indent=2)+'\n'
            (root/'run-script-stdout.txt').write_text('Environment prepared\n'+text+(text if duplicate else ''))
            return startup_failure(root)

    def test_structured_setup_failure_preserves_zero_observed_tests(self):
        value=self.parse(self.report())
        self.assertEqual(value['kind'],'mocha_before_all')
        self.assertEqual(value['named_tests_observed'],0)
        self.assertEqual(value['source_paths'],['src/groups/membership.js'])
        self.assertEqual(len(value['stdout_sha256']),64)

    def test_ordinary_failures_missing_reports_and_ambiguous_reports_do_not_qualify(self):
        for change in ({'tests':[{'title':'named case'}]}, {'stats':{'tests':1,'failures':1}},
                       {'failures':[None]}, {'failures':[{'err':None}]}, {'stats':{}}, {'passes':[{}]}):
            with self.subTest(change=change):
                self.assertIsNone(self.parse(self.report()|change))
        self.assertIsNone(self.parse(self.report(),duplicate=True))
        self.assertIsNone(self.parse({'tests':[],'stats':{'failures':0}}))

    def test_infrastructure_messages_and_nonproject_stacks_do_not_qualify(self):
        for stack in ('Error: network timeout\n at f (src/a.js:1:2)',
                      'TypeError: install failed\n at f (node_modules/x/a.js:1:2)',
                      'TypeError: invalid\n at f (src/../outside.js:1:2)'):
            document=self.report();document['failures'][0]['err']['stack']=stack
            self.assertIsNone(self.parse(document))

    def test_zero_named_tests_still_fail_without_a_verified_witness(self):
        config={'fail_to_pass':['new'],'pass_to_pass':['old']}
        with self.assertRaisesRegex(ValueError,'no matching'):
            test_counts(config,{'tests':[]})
        measured=test_counts(config,{'tests':[]},startup_rejected=True)
        self.assertEqual(measured['f2p_observed'],0)
        self.assertEqual(measured['p2p_observed'],0)
        self.assertEqual(measured['f2p_passed'],0)
        with self.assertRaises(ValueError):test_counts(config,{'tests':[]},startup_rejected='yes')

    def environment(self, root, result):
        env=SWEProEnvironment.__new__(SWEProEnvironment)
        env.root=root/'output';env._gold_controls={}
        env._grade=Mock(return_value=result)
        case=root/'case';(case/'solution').mkdir(parents=True)
        (case/'solution/gold_patch.diff').write_text('private author patch')
        return env,NS(task_id='task',env=str(case),metadata={'task_checksum':'a'*64})

    def test_healthy_gold_is_private_cached_and_immutable(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            env,task=self.environment(root,{'resolved':True,'rewards':{'reward':1}})
            evidence=env._gold_control(task,'immutable-image')
            self.assertEqual(env._gold_control(task,'immutable-image'),evidence)
            self.assertEqual(env._grade.call_count,1)
            self.assertIs(env._grade.call_args.kwargs['check_startup'],False)
            data=json.loads(Path(evidence['path']).read_bytes())
            self.assertEqual(data['model_calls'],0)
            self.assertEqual(data['task_checksum'],task.metadata['task_checksum'])
            self.assertNotIn('private author patch',json.dumps(data))
            Path(evidence['path']).write_text('{}')
            with self.assertRaisesRegex(ValueError,'receipt changed'):env._gold_control(task,'immutable-image')

    def test_unhealthy_gold_cannot_certify_a_model_failure(self):
        with TemporaryDirectory() as directory:
            env,task=self.environment(Path(directory),{'resolved':False,'rewards':{'reward':0}})
            with self.assertRaisesRegex(RuntimeError,'gold control failed'):env._gold_control(task,'immutable-image')
            self.assertEqual(env._gold_controls,{})
