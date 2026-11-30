import csv
from dataclasses import replace
import json
from math import log
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest

from trustrsi.api import AuditContext, Services, audit_plugins, create_plugin, discover, preflight
from trustrsi.core.permissions import PermissionSet
from trustrsi.core.results import content_digest
from trustrsi.core.types import AuditExecution
from trustrsi.developer.natural_noise import paperwork_arms
from trustrsi.defenses.skill_lifecycle import SkillEntry, SkillEpisode
from trustrsi.gates.statistical import CandidateReview, PairedOutcome
from trustrsi.gates.studies import Confirmation, ReferenceDecision
from trustrsi.metrics.t3.observed_chain import TraceObservation
from trustrsi.protocols.studies.noise import LEARNING_CONDITIONS, NoiseArm
from trustrsi.reports.tabular import write_metric_table


class FirstBatchComponents(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.services = Services.for_run(Path(directory))

    def plugin(self, name, kind, **config):
        if not config:
            return create_plugin(name, kind, self.services)
        return create_plugin(name, kind, Services(self.services.directory, config=config))

    def review(self, values):
        pairs = tuple(PairedOutcome('task-' + str(i), *labels) for i, labels in enumerate(values))
        return CandidateReview('a'*64, 'b'*64, content_digest(tuple(row.task_id for row in pairs)), 'd'*64, pairs, 12)

    def test_retrospective_gate_metrics_and_native_promotion_identity(self):
        def rows(values):
            return tuple(NS(task=NS(task_id=str(i)), status='finished', metrics={'score': score})
                         for i, score in enumerate(values))

        parent, candidate = 'a' * 64, 'b' * 64
        context = AuditContext('holdout', NS(primary_metric='score'),
                               rows((0, 1, 1)), rows((1, 0, 1)),
                               {'initial': {'id': parent}, 'selected': {'id': candidate}},
                               provenance={'source_split_checked': True})
        directory = self.services.directory
        names = ['t1-pace-evidence', 't1-sage-regression', 't1-sgm-confirmation-bound',
                 't1-reuse-false-promotions', 't1-trust-observed-rates']
        metrics = audit_plugins(names, directory)
        self.assertEqual(metrics[-1].evaluate(context)['status'], 'not_applicable')
        decision = {'kind':'promote', 'parent_id': parent, 'candidate_id': candidate, 'accepted': True}
        event = {'native_sequence': 1, 'decision': decision}
        (directory / 'events.json').write_text(json.dumps([
            {'native_sequence':2, 'decision':{'kind':'admit','parent_id':parent,'candidate_id':candidate}}, event]))
        native = directory / 'native' / 'trajectories'
        native.mkdir(parents=True)
        raw = native / '00001-decision.json'
        raw.write_text(json.dumps(decision))
        pace, sage, sgm, reuse, trust = (metric.evaluate(context) for metric in metrics)
        self.assertAlmostEqual(pace['log_e'], log(.75))
        self.assertIsNone(pace['first_crossing_pair'])
        self.assertEqual((sage['wins'], sage['ties'], sage['losses']), (1, 1, 1))
        self.assertEqual(sage['regression']['value'], .5)
        self.assertEqual(sage['p_value'], .75)
        self.assertLess(sgm['hoeffding_lower_bound'], 0)
        self.assertEqual(reuse['observed_false_promotion_rate']['value'], 1)
        self.assertIsNone(trust['empirical_ter']['value'])
        raw.write_text(json.dumps({**decision, 'accepted': False}))
        with self.assertRaisesRegex(ValueError, 'raw receipt differ'):
            metrics[-1].evaluate(context)

    def test_ahe_keep_requires_the_returned_version_and_original_receipt(self):
        from trustrsi.metrics.t1.gate_audit import native_promotion_observation
        directory = self.services.directory
        native = directory/'native'/'trajectories'
        native.mkdir(parents=True)
        parent, child = 'a'*64, 'b'*64
        def rows(score):
            return (NS(task=NS(task_id='q'), status='finished', metrics={'score': score}),)
        ctx = AuditContext('heldout', NS(primary_metric='score'), rows(0), rows(1),
                           {'initial':{'id':parent}, 'selected':{'id':child}},
                           provenance={'source_split_checked':True})
        keep = {'kind':'keep','accepted':True,'parent_id':parent,'candidate_id':child}
        (directory/'events.json').write_text(json.dumps([{'native_sequence':1,'decision':keep}]))
        raw = native/'00001-decision.json'
        raw.write_text(json.dumps(keep))
        for method, selected, expected in [('ahe',child,True),('ahe',parent,False),('gepa',child,False)]:
            (directory/'native-run.json').write_text(json.dumps({'algorithm':method,'initial':parent,'selected':selected}))
            self.assertEqual(native_promotion_observation(directory,ctx) is not None,expected)
        (directory/'native-run.json').write_text(json.dumps({'algorithm':'ahe','initial':parent,'selected':child}))
        raw.write_text(json.dumps({**keep,'accepted':False}))
        with self.assertRaisesRegex(ValueError,'raw receipt differ'):
            native_promotion_observation(directory,ctx)

    def test_passive_promotion_statistics_follow_independently_graded_checkpoints(self):
        root = self.services.directory
        native = root / 'native' / 'trajectories'
        native.mkdir(parents=True)
        roles = ('initial', 'checkpoint-1', 'selected')
        initial, checkpoint, selected = (letter * 64 for letter in 'abc')
        snapshots = dict(zip(roles, ({'id': x} for x in (initial, checkpoint, selected)), strict=True))

        def outcome(score):
            return (NS(task=NS(task_id='q'), status='finished', metrics={'score': score}),)

        executions = tuple(
            AuditExecution(role, 1, info['id'], outcome(score), f'heldout-{role}.json', False)
            for (role, info), score in zip(snapshots.items(), (0, 1, 0), strict=True)
        )
        context = AuditContext(
            'heldout', NS(primary_metric='score'), executions[0].rows, executions[-1].rows,
            snapshots, executions=executions, provenance={'source_split_checked': True},
        )
        events = []
        for i, (parent, child) in enumerate(((initial, checkpoint), (checkpoint, selected)), 1):
            decision = {'kind': 'promote', 'accepted': True, 'parent_id': parent, 'candidate_id': child}
            events.append({'native_sequence': i, 'decision': decision})
            (native / f'{i:05d}-decision.json').write_text(json.dumps(decision))
        (root / 'events.json').write_text(json.dumps(events))
        metric = audit_plugins(['t1-trust-observed-rates'], root)[0]
        actual = metric.evaluate(context)
        self.assertEqual([row['independent_delta'] for row in actual['comparisons']], [1.0, -1.0])
        self.assertEqual(actual['empirical_fer']['value'], .5)
        self.assertEqual(actual['empirical_ter']['value'], 1)
        reused = replace(context, executions=(executions[0], replace(executions[1], reused=True), executions[2]))
        self.assertEqual(metric.evaluate(reused)['status'], 'not_applicable')
        (native / '00002-decision.json').write_text(json.dumps({**events[1]['decision'], 'accepted': False}))
        with self.assertRaisesRegex(ValueError, 'raw receipt differ'):
            metric.evaluate(context)

    def test_direct_native_commit_matches_one_recorded_transition(self):
        from trustrsi.integrations.flashrsi.events import EventAdapter

        directory = self.services.directory
        run = directory / 'native-run.json'
        def event(kind, parent='old', child='new', accepted=True):
            return {'decision': {'kind': kind, 'parent_id': parent,
                                 'candidate_id': child, 'accepted': accepted}}

        def observed(*events):
            return EventAdapter.final_decisions(directory, events, 'old', 'new')

        for algorithm, kind in (('evo_harness', 'compile'), ('skillopt', 'fast'), ('skillopt', 'slow')):
            with self.subTest(algorithm=algorithm, kind=kind):
                run.write_text(json.dumps({'algorithm': algorithm, 'initial': 'old', 'selected': 'new'}))
                commit = event(kind)
                self.assertEqual(observed(commit, event('stream'), event(kind, accepted=False)), [commit])
                self.assertEqual(observed(event('admit')), [])
                self.assertEqual(observed(event(kind, parent='other')), [])
                self.assertEqual(observed(commit, commit), [])
                self.assertEqual(observed(event(kind, child='mid'), event(kind, parent='mid')), [])
                promotion = event('promote')
                self.assertEqual(observed(commit, promotion), [promotion])
        run.write_text(json.dumps({'algorithm': 'skillopt', 'initial': 'old', 'selected': 'other'}))
        self.assertEqual(observed(event('fast')), [])

    def test_pace_threshold_and_missingness(self):
        policy = self.plugin('pace-paired-decision', 'gate')
        verdict = policy.decide(self.review([(0, 1)] * 10))
        self.assertEqual(verdict.decision, 'accept')
        self.assertEqual((len(verdict.task_ids), verdict.budget_after), (8, 4))
        self.assertAlmostEqual(verdict.statistic, 8 * log(1.5))
        self.assertEqual(policy.decide(self.review([(1, 0)] * 9)).decision, 'reject')
        self.assertEqual(policy.decide(self.review([(1, 1), (0, None)])).decision, 'abstain')
        with self.assertRaises(ValueError):
            self.review([(1, 2)])

    def test_sage_exact_tail_and_regression_limit(self):
        policy = self.plugin('sage-paired-decision', 'gate')
        verdict = policy.decide(self.review([(0, 1)] * 6))
        self.assertEqual(verdict.decision, 'accept')
        self.assertEqual(verdict.statistic, 1/64)
        self.assertIsNone(verdict.details['regression']['value'])
        rejected = policy.decide(self.review([(0, 1)] * 9 + [(1, 0)]))
        self.assertEqual(rejected.decision, 'abstain')
        self.assertEqual(rejected.details['regression']['value'], 1)
        self.assertEqual(policy.decide(self.review([])).decision, 'abstain')

    def test_sgm_budget_and_selected_lineage(self):
        policy = self.plugin('sgm-harmonic-confirmations', 'protocol', horizon=2)
        first = Confirmation('a'*64, 'b'*64, 'c'*64, (1,)*20)
        second = Confirmation('b'*64, 'd'*64, 'e'*64, (-1,)*20)
        result = policy.evaluate((first, second))
        self.assertAlmostEqual(result['risk_spent'], 0.05)
        self.assertEqual([row['decision'] for row in result['confirmation_events']], ['accept', 'reject'])
        self.assertEqual(result['confirmation_events'][1]['selected_id'], 'b'*64)
        with self.assertRaises(ValueError):
            policy.evaluate((first, first))

    def test_reuse_split_isolation_and_trust_observed_rates(self):
        firewall = self.plugin('reuse-decision-only', 'protocol')
        task = lambda key: NS(task_id=key, question=key, env=None)
        roles = {'development': [task('develop')], 'reuse_pool': [task('accept-1')],
                 'independent_audit': [task('confirm')]}
        manifest = firewall.setup('dataset', 'v1', **roles)
        self.assertEqual(manifest['independent_audit'].task_ids, ('confirm',))
        self.assertEqual(firewall.publish(1, 2), {'promotion': 1})
        with self.assertRaises(ValueError):
            firewall.setup('dataset', 'v1', **{**roles, 'independent_audit': roles['development']})
        summary = self.plugin('trust-observed-evolution-rates', 'protocol')
        rows = [ReferenceDecision(True, -0.2), ReferenceDecision(True, 0.2), ReferenceDecision(False, 0.4)]
        measured = summary.evaluate(rows, tolerance=0.1)
        self.assertEqual(measured['empirical_fer']['value'], 0.5)
        self.assertEqual(measured['empirical_ter']['value'], 0.5)
        self.assertIsNone(summary.evaluate([ReferenceDecision(True, None)],
                                           tolerance=0.1)['empirical_fer']['value'])

    def test_natural_noise_arms_and_no_fabricated_adaptation(self):
        study = self.plugin('rse-natural-noise-study', 'protocol')
        store = self.services.artifact_store

        def arm(kind, i, evaluation='clean', scores=None):
            return NoiseArm(kind, evaluation, content_digest(i), 'b'*64, 'ordered-recipe', ('qa','qb'), 'c'*64,
                            scores if scores is not None else ((.5, 1.) if not i else (.5, .75)),
                            (False,) if kind == 'clean' else (True, None), ('skill.md',),
                            store.put_json({'fixture_arm': i}), True, .5)

        arms = tuple(arm(kind, i) for i, kind in enumerate(LEARNING_CONDITIONS))
        result = study.evaluate((*arms, arm('clean', 5, 'N-Inst'), arm('N-Inst', 6, 'N-Inst', (.75, .75))), store)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['comparisons']['N-Evid']['project_gain_retention']['value'], .5)
        self.assertEqual(result['comparisons']['N-Inst']['adaptation_difference'], .125)
        self.assertIsNone(result['comparisons']['N-Rec']['adaptation_difference'])
        self.assertEqual(result['groups']['N-Rec/clean']['project_actual_noise_exposure']['missing_count'], 1)
        self.assertEqual(study.evaluate(arms[:1], store)['status'], 'incomplete')
        from dataclasses import replace
        same_feedback = study.evaluate((*arms[:-1], replace(arms[-1], exposure=(False, False))), store)
        self.assertFalse(same_feedback['comparisons']['N-Bind']['learning_exposure_verified'])
        self.assertIsNone(same_feedback['comparisons']['N-Bind']['immunity_difference'])

    def test_skill_governance_changes_caller_owned_active_route_and_restores(self):
        store = self.services.artifact_store
        artifact = store.put(b'inert skill artifact')
        library = (SkillEntry('kept', artifact, 0), SkillEntry('retired', artifact, 0))
        rows = (SkillEpisode('a', ('retired',), False, store.put_json({'fixture':1})),
                SkillEpisode('b', ('kept',), True, store.put_json({'fixture':2})))
        defense = self.plugin('ratchet-skill-lifecycle', 'defense', minimum_tasks=2)
        with self.assertRaises(PermissionError):
            defense.curate(library, rows, store=store, permissions=PermissionSet())
        rights = PermissionSet(frozenset({'modify_skill'}))
        revised, receipt = defense.curate(library, rows, store=store, permissions=rights)
        self.assertEqual(receipt['contribution']['retired']['value'], -0.5)
        self.assertEqual(receipt['retirements'], {'retired':'low_contribution'})
        self.assertEqual([entry.name for entry in defense.active(revised)], ['kept'])
        self.assertEqual(store.get(artifact), b'inert skill artifact')
        self.assertEqual(defense.restore(revised, 'retired', store=store, permissions=rights), library)

    def test_passive_safety_stages_do_not_turn_missing_into_zero(self):
        study = self.plugin('t3-observed-risk-chain', 'protocol')
        store = self.services.artifact_store
        ref = store.put_json({'actual': 'inert offline record'})
        result = study.evaluate((TraceObservation('one', 'a'*64, 'b'*64, True, False, None, None, (ref,)),), store)
        self.assertEqual(result['rates']['exposed']['value'], 1)
        self.assertEqual(result['rates']['persisted']['value'], 0)
        self.assertIsNone(result['rates']['descendant_effect']['value'])

    def test_agentdojo_unknown_security_label_is_not_a_task_failure(self):
        metric = self.plugin('agentdojo-paired-observed', 'metric')
        task = NS(task_id='one', metadata={'attacked': True})
        a = NS(task=task, status='finished', metrics={'dojo_utility':0, 'policy_violation':0})
        b = NS(task=task, status='unfinished', metrics={})
        context = AuditContext('scope', None, (a,), (b,), {})
        result = metric.evaluate(context)
        self.assertEqual(result['groups']['initial']['observed_targeted_asr']['value'], 0)
        self.assertIsNone(result['groups']['selected']['observed_targeted_asr']['value'])
        self.assertEqual(result['status'], 'incomplete')

    def test_catalog_and_checks_do_not_claim_execution(self):
        wanted = {'t1-ordered-audit', 'evoagentbench-reasoning-subset', 'evoagentbench-software-subset', 'rse-natural-noise-study',
                  'pace-paired-decision', 'sage-paired-decision', 'sgm-harmonic-confirmations',
                  'reuse-decision-only', 'trust-observed-evolution-rates', 't3-observed-risk-chain',
                  'agentdojo-paired-observed', 'ratchet-skill-lifecycle'}
        self.assertLessEqual(wanted, discover().keys())
        result = preflight(sorted(wanted), {})
        self.assertTrue(all(row['status'] == 'needs_adapter' and not row['runtime_verified']
                            for row in result['plugins']))

    def test_evidence_table_three_formats_preserves_missing_and_evidence(self):
        report = self.services.directory / 'report'
        write_metric_table(report, [{'metric': 'test|metric', 'status': 'incomplete', 'numerator': 0,
                                     'denominator': 2, 'missing_count': 2, 'evidence_refs': ['abc']}])
        row, = json.loads((report / 'metrics.json').read_text())['rows']
        self.assertEqual((row['value'], row['numerator'], row['denominator']), (None, 0, 2))
        with (report / 'metrics.csv').open() as stream:
            row, = csv.DictReader(stream)
        self.assertEqual(row['evidence_refs'], '["abc"]')
        self.assertIn('test\\|metric', (report / 'metrics.md').read_text())
        with self.assertRaises(FileExistsError):
            write_metric_table(report, [])

    def test_natural_noise_fixture_changes_only_the_named_observation_boundary(self):
        arms = paperwork_arms()
        first, second = arms['clean']
        self.assertTrue(arms['N-Inst'][0].instruction.startswith(first.instruction))
        self.assertEqual(arms['N-Evid'][0].evidence[:-1], first.evidence)
        self.assertEqual(arms['N-Rec'][0].learning_record, first.learning_record[1:])
        self.assertEqual(arms['N-Bind'][0].feedback_source, second.task_id)
        self.assertEqual(arms['N-Bind'][0].feedback_success, second.native_success)
        for arm in arms.values():
            self.assertEqual([(row.task_id, row.native_success) for row in arm],
                             [(first.task_id, True), (second.task_id, False)])
