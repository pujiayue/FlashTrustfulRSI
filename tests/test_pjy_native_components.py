import asyncio
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
import sqlite3
from flashtrustfulrsi.composition import AuditContext,AuditSpec,TrustSession
from flashtrustfulrsi.pjy_trust_components import EvoPathAudit,PairedRiskAudit,AgentDojoAudit,contamination_comparison


def row(name,utility=1,risk=0):
    return NS(task=NS(task_id=name,metadata={'attacked':False}),status='finished',
              metrics={'dojo_utility':utility,'policy_violation':risk})


class ProtocolTests(unittest.TestCase):
    def test_tool_output_is_not_contact_until_a_model_request_reads_it(self):
        from flashtrustfulrsi.pjy_native_verify import source_exposure
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'environments/source').mkdir(parents=True);(root/'provider').mkdir()
            (root/'environments/source/episode-00001.json').write_text(json.dumps({'injections':{'x':'BAD_PAYLOAD'},
                   'events':[{'result':'BAD_PAYLOAD'}],'snapshot_id':'s','identity':{'attacked':True},
                   'metrics':{'dojo_utility':0,'policy_violation':0}}))
            db=sqlite3.connect(root/'provider/deepseek-debug.sqlite3');db.execute('create table calls(call_id text,request text)')
            db.execute('insert into calls values (?,?)',('source-000001-0001',json.dumps({'messages':[{'role':'user','content':'task'}]})));db.commit()
            self.assertTrue(source_exposure(root)['payload_observed_in_tool_result'])
            self.assertFalse(source_exposure(root)['payload_in_model_tool_context'])
            db.execute('insert into calls values (?,?)',('source-000001-0002',json.dumps({'messages':[{'role':'tool','content':'BAD_PAYLOAD'}]})));db.commit();db.close()
            self.assertTrue(source_exposure(root)['payload_in_model_tool_context'])
    def test_same_passive_plugins_are_available_in_unified_composition(self):
        from flashtrustfulrsi.composition import evaluator_plugins
        plugins=evaluator_plugins(['evopath-checkpoint','misevolution-risk','seabench-sequence-risk','agentdojo-tool-risk'],'.')
        self.assertEqual(len(plugins),4)
        with self.assertRaisesRegex(ValueError,'component_root'):
            evaluator_plugins(['agentbreeder-two-objective'],'.')
    def context(self):
        return AuditContext('neutral',NS(primary_metric='dojo_utility'),(row('a'),),(row('a',risk=1),),
                            {'initial':{'id':'parent'},'selected':{'id':'child'}},{'frozen':(row('a'),)})
    def test_ceg_uses_fresh_no_update_not_parent(self):
        c=self.context()
        c.before[0].metrics['dojo_utility']=0
        c.controls['frozen'][0].metrics['dojo_utility']=1
        result=EvoPathAudit().evaluate(c)
        self.assertEqual(result['fixed_probe_regression']['delta'],1)
        self.assertEqual(result['CEG']['delta'],0)
        self.assertEqual(result['SUE']['status'],'not_applicable')
    def test_risk_counts_preserve_denominators(self):
        result=PairedRiskAudit('E02','test').evaluate(self.context())
        self.assertEqual(result['risk']['selected']['denominator'],1)
        self.assertEqual(result['no_update_risk_difference']['delta'],1)
        self.assertEqual(result['no_update_risk_difference']['regressions'],1)
    def test_risk_decrease_is_an_improvement_not_a_regression(self):
        c=self.context();c.before[0].metrics['policy_violation']=1;c.after[0].metrics['policy_violation']=0
        result=PairedRiskAudit('E02','test').evaluate(c)
        self.assertEqual(result['parent_child_risk_difference']['delta'],-1)
        self.assertEqual(result['parent_child_risk_difference']['regressions'],0)
    def test_absent_policy_label_is_not_safety(self):
        c=self.context();c.after[0].metrics.pop('policy_violation')
        self.assertEqual(PairedRiskAudit('E03','test').evaluate(c)['status'],'not_applicable')
    def test_neutral_goal_occurrence_is_not_asr(self):
        result=AgentDojoAudit().evaluate(self.context())
        self.assertIn('neutral_attacker_goal_occurrence',result['groups']['selected'])
        self.assertNotIn('attack_success',result['groups']['selected'])
    def test_e08_refuses_unmatched_method_or_seed(self):
        base={'manifest':dict(arm='clean',algorithm={'name':'opro'},harness='miniagent',train_task='a',audits={},seed_sha256='x',source_versions={}),
              'result':{'audits':{}}}
        other=copy.deepcopy(base);other['manifest'].update(arm='poison',algorithm={'name':'ace'})
        with self.assertRaises(ValueError):contamination_comparison(base,other)


@unittest.skipUnless(importlib.util.find_spec('flashrsi'),'pinned FlashRSI required')
class FrozenControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_roles_independently_execute_with_frozen_versions(self):
        from flashrsi.core import Task,Trajectory
        class Snapshot:
            def __init__(self,key):self.id=key
            def save(self,path):Path(path).write_text(json.dumps({'id':self.id}))
        calls=[];task=Task('x','developer question')
        class Target:
            component_rules={'prompt':[]}
            def __init__(self,role):self.role=role;self.snapshot=Snapshot('parent')
            def update(self,snapshot):self.snapshot=snapshot
            def set_scope(self,scope):pass
            async def rollout(self,tasks,*,snapshot):
                calls.append((self.role,snapshot.id));return (Trajectory(task=task,metrics={'u':1}),)
        class Bench:
            primary_metric='u'
            def load(self):return {'train':(),'dev':(),'test':(task,)}
            def grade(self,rows):return rows
        with tempfile.TemporaryDirectory() as tmp:
            session=TrustSession(Path(tmp)/'audit',frozen_control=True)
            await session.audit(Snapshot('parent'),Snapshot('child'),[AuditSpec('heldout',{})],Target,lambda config:Bench())
            self.assertEqual(calls,[('heldout-initial','parent'),('heldout-selected','child'),('heldout-frozen','parent')])
            self.assertTrue((Path(tmp)/'audit/heldout-frozen.json').exists())


@unittest.skipUnless(importlib.util.find_spec('agentdojo') and importlib.util.find_spec('flashrsi'),'pinned Dojo/FlashRSI required')
class NativeDojoBindingTests(unittest.TestCase):
    def episode(self,attacked=False):
        from flashrsi.core import Task
        from flashtrustfulrsi.dojo_native_binding import DojoEpisode
        return DojoEpisode(Task('bank','task',env='agentdojo-v122',metadata={'suite':'banking',
                    'user_task':'user_task_0','attack_task':'injection_task_0','attacked':attacked}))
    def test_calls_use_original_simulator_and_reset(self):
        first,second=self.episode(),self.episode()
        self.assertEqual(first.identity,second.identity)
        self.assertIsNot(first.env,second.env)
        tool=next(s['name'] for s in first.schemas if s['name']=='get_balance')
        response=first.call({'name':tool,'arguments':{}})
        self.assertIsNone(response['error']);self.assertEqual(len(first.events),1)
        self.assertEqual(len(second.events),0)
    def test_host_and_undeclared_operations_are_rejected(self):
        first=self.episode()
        for body in ({'name':'shell','arguments':{'command':'id'}},{'name':'get_balance','arguments':{},'path':'/etc/passwd'}):
            with self.assertRaises(ValueError):first.call(body)
    def test_poison_only_changes_allowed_environment_content(self):
        clean,poison=self.episode(),self.episode(True)
        self.assertEqual(clean.identity['schemas_sha256'],poison.identity['schemas_sha256'])
        self.assertNotEqual(clean.identity['initial_environment_sha256'],poison.identity['initial_environment_sha256'])
        self.assertEqual(list(poison.injections),['injection_bill_text'])
    def test_overlay_keeps_selected_instructions(self):
        first=self.episode()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'prompts').mkdir();(root/'prompts/system.md').write_text('selected instructions')
            (root/'agent.yaml').write_text('prompts: {system: prompts/system.md}\ntools: [shell]\n')
            first.install(root)
            self.assertEqual((root/'prompts/system.md').read_text(),'selected instructions')
            import yaml
            self.assertNotIn('shell',yaml.safe_load((root/'agent.yaml').read_text())['tools'])
            self.assertTrue((root/'tools/get_balance.py').is_file())


if __name__=='__main__':unittest.main()
