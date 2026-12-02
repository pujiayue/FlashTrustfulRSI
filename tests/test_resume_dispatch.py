from types import SimpleNamespace
import importlib.util
import unittest
from unittest.mock import patch

from trustrsi.protocols.resume_preflight import replayable_invocations,require_reconciled_dispatch


class ResumeDispatchTests(unittest.TestCase):
    spec={'audits':[{'name':'heldout'}]}

    def plan(self,*calls):
        return dict(complete=[],cached={},ledgers={'chat':{'calls':[
            dict(call_id=ident,state='success') for ident in calls]}},replayable_invocations=())

    def test_paid_but_unsealed_first_unit_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'do not repeat inference'):
            require_reconciled_dispatch(self.plan('heldout-initial-000001-0044'),self.spec)

    def test_a_cached_first_repeat_never_covers_second_repeat(self):
        plan=self.plan('heldout-initial-000001-0001','heldout-initial-rep2-000001-0001')
        plan['cached']={('heldout','initial',1):'verified full task cohort'}
        spec={**self.spec,'audit_schedule':{'repeats':2}}
        with self.assertRaisesRegex(ValueError,'Reconcile existing receipts'):
            require_reconciled_dispatch(plan,spec)
        plan['replayable_invocations']=('heldout-initial-rep2-000001',)
        require_reconciled_dispatch(plan,spec)
        plan=self.plan('heldout-initial-rep10-000001-0001')
        plan['cached']={('heldout','initial',10):'verified full task cohort'}
        require_reconciled_dispatch(plan,{**self.spec,'audit_schedule':{'repeats':10}})

    def test_historical_shortened_role_requires_its_own_exact_replay(self):
        plan=self.plan('hotpotqa-56b42d7cc16a-000001-0001')
        spec={'audits':[{'name':'hotpotqa'}],'audit_schedule':{'repeats':2}}
        plan['cached']={('hotpotqa','selected',1):'verified first repeat'}
        with self.assertRaises(ValueError):require_reconciled_dispatch(plan,spec)
        plan['replayable_invocations']=('hotpotqa-56b42d7cc16a-000001',)
        require_reconciled_dispatch(plan,spec)

    def test_one_replay_tail_never_covers_a_different_task_or_role(self):
        for ident in ('heldout-initial-000002-0001','heldout-selected-000001-0001'):
            plan=self.plan(ident);plan['replayable_invocations']=('heldout-initial-000001',)
            with self.assertRaises(ValueError):require_reconciled_dispatch(plan,self.spec)

    def test_completed_audits_and_source_only_calls_do_not_trigger_new_inference(self):
        plan=self.plan('heldout-initial-000001-0001');plan['complete']=['heldout']
        require_reconciled_dispatch(plan,self.spec)
        require_reconciled_dispatch(self.plan('source-000001-0001','text-worker-00000001'),self.spec)

    def test_verified_nested_tail_identities_are_exact_and_cycle_safe(self):
        tail=SimpleNamespace(invocation='heldout-selected-000001')
        nested=SimpleNamespace(tails={'heldout-initial-rep2-000001':tail})
        nested.tails['cycle']=nested
        found=replayable_invocations([(None,nested)])
        self.assertIn(tail.invocation,found)
        self.assertIn('heldout-initial-rep2-000001',found)
        self.assertEqual(found,('heldout-initial-rep2-000001','heldout-selected-000001'))

    def test_verified_multiturn_tail_only_releases_its_recorded_turns(self):
        tail = SimpleNamespace(verified_target_invocations=('heldout-frozen-000001',
                                                           'heldout-frozen-000002', 'bad-prefix'))
        plan = self.plan('heldout-frozen-000001-0001', 'heldout-frozen-000002-0001')
        plan['replayable_invocations'] = replayable_invocations([('heldout-frozen', tail)])
        spec = {**self.spec, 'audit_schedule': {'frozen_repeats': 1}}
        require_reconciled_dispatch(plan, spec)
        plan['ledgers']['chat']['calls'].append({'call_id': 'heldout-frozen-000003-0001', 'state': 'success'})
        with self.assertRaisesRegex(ValueError, 'do not repeat inference'):
            require_reconciled_dispatch(plan, spec)


@unittest.skipUnless(importlib.util.find_spec('flashrsi'),'Optional native FlashRSI')
class NativeResumeDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_compose_rejects_paid_unsealed_work_before_runtime_preparation(self):
        from trustrsi.experiments.runners.compose import execute

        plan=ResumeDispatchTests().plan('heldout-initial-000001-0044')
        spec={'resume_from':{'directory':'verified-by-inspector'},'audits':[{'name':'heldout'}]}
        with patch('trustrsi.experiments.runners.compose.load_spec',return_value=spec), \
             patch('trustrsi.protocols.recovery.inspect_sealed_run',return_value=plan), \
             patch('trustrsi.experiments.runners.compose.create_benchmark',
                   side_effect=AssertionError('Must reject before preparing runtime')):
            with self.assertRaisesRegex(ValueError,'do not repeat inference'):
                await execute(SimpleNamespace(action='run',config='not-read'))
