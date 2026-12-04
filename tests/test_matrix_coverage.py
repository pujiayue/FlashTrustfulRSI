import unittest
from trustrsi.experiments.reports.coverage import grid

class CoverageTests(unittest.TestCase):
    def test_recheck_only_reads_the_named_run_in_a_sealed_batch(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from scripts.pjy_matrix_report import recheck_attempts

        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = {'algorithm': 'rrsi', 'harness': 'claude_code', 'source_benchmark': 'browsecomp'}
            jobs = [{**config, 'job_id': name} for name in ('accepted', 'pending')]
            (root / 'batch.json').write_text(json.dumps({'jobs': jobs}))
            historical, pending = [
                {**job, 'batch': str(root), 'audits': {}, 'online_verified': False} for job in jobs
            ]
            historical.update(state={'status': 'completed'}, online_verified=True)
            pending['state'] = {'status': 'running'}
            accepted_run = root / 'runs' / 'accepted'
            accepted_run.mkdir(parents=True)
            (accepted_run / 'result.json').write_text('would fail parsing if read')
            result_dir = root / 'runs' / 'pending'
            result_dir.mkdir()
            (result_dir / 'status.json').write_text(json.dumps({'status': 'failed'}))

            archived, updated = recheck_attempts([historical, pending], [root], {'pending'})
            self.assertIs(archived, historical)
            self.assertEqual(updated['state']['status'], 'failed')
            (accepted_run / 'result.json').unlink()
            with self.assertRaisesRegex(ValueError, 'previously accepted'):
                recheck_attempts([historical, pending], [root], {'accepted'})
            with self.assertRaisesRegex(ValueError, 'Missing selected recheck jobs: absent'):
                recheck_attempts([historical, pending], [root], {'absent'})

    def test_minimal_launch_record_derives_transfer_from_the_sealed_manifest(self):
        inventory = {'algorithms': ['opro'], 'benchmarks': ['hotpotqa', 'musique'], 'harnesses': ['miniagent']}
        attempt = {'algorithm': 'opro', 'harness': 'miniagent', 'source_benchmark': 'hotpotqa',
                   'audit_benchmarks_by_name': {'heldout': 'musique'}, 'batch': 'wave', 'job_id': 'resume',
                   'state': {'status': 'completed'}, 'online_verified': True}
        _, target = grid(inventory, [attempt])
        self.assertEqual(target['benchmark'], 'musique')
        self.assertEqual(target['transfer_only_completed'], 1)
        self.assertEqual(target['source_attempts'], [])

    def test_signed_finance_defaults_exclude_optimizers_that_require_unit_scores(self):
        inventory = {'algorithms': ['ace', 'rrsi', 'darwinx'], 'benchmarks': ['hotpotqa'],
                     'harnesses': ['pi', 'hermes']}
        cells = grid(inventory, [], extra_benchmarks=['evopath-finance-subset'])
        exclusions = [x for x in cells if x['status'] == 'not_applicable_source_score']
        self.assertEqual({(x['algorithm'], x['benchmark'], x['harness']) for x in exclusions},
                         {(method, 'evopath-finance-subset', harness)
                          for method in ('rrsi', 'darwinx') for harness in ('pi', 'hermes')})
        self.assertTrue(all('signed episode_score' in x['source_incompatibility'] for x in exclusions))
        observed = {'algorithm': 'darwinx', 'harness': 'pi', 'source_benchmark': 'evopath-finance-subset',
                    'audit_benchmarks': ['evopath-finance-subset'], 'batch': 'wave', 'job_id': 'darwinx-pi',
                    'state': {'status': 'completed'}, 'online_verified': True}
        completed = grid(inventory, [observed], extra_benchmarks=['evopath-finance-subset'])
        cell, = [x for x in completed if x['algorithm'] == 'darwinx' and x['harness'] == 'pi'
                 and x['benchmark'] == 'evopath-finance-subset']
        self.assertEqual(cell['status'], 'source_recipe_completed')
        self.assertEqual(cell['source_attempts'], ['wave/runs/darwinx-pi'])

    def test_corrected_preflight_remains_waiting_until_its_first_online_run(self):
        inventory = {'algorithms': ['ace'], 'benchmarks': ['widesearch'], 'harnesses': ['pi']}
        recipe = {'algorithm': 'ace', 'harness': 'pi', 'source_benchmark': 'widesearch',
                  'audit_benchmarks': ['widesearch'], 'batch': 'wave'}
        rejected = {**recipe, 'job_id': 'rejected', 'state': {'status': 'preflight_failed'}}
        waiting = {**recipe, 'job_id': 'ready', 'state': {'status': 'not_started'}, 'preflight_ready': True}
        failed = {**recipe, 'job_id': 'failed', 'state': {'status': 'failed'}}
        self.assertEqual(grid(inventory, [rejected])[0]['status'], 'needs_fix')
        self.assertEqual(grid(inventory, [rejected, waiting])[0]['status'], 'not_verified')
        self.assertEqual(grid(inventory, [rejected, failed, waiting])[0]['status'], 'needs_fix')

    def test_failed_run_preserves_official_usage_without_certifying_cell(self):
        import json
        from pathlib import Path
        import sqlite3
        import tempfile
        from contextlib import closing
        from trustrsi.experiments.reports.coverage import collect_batch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / 'runs' / 'failed'
            provider = run / 'provider-chat'
            provider.mkdir(parents=True)
            (root / 'batch.json').write_text(json.dumps({'jobs': [{'job_id': 'failed'}]}))
            (run / 'status.json').write_text(json.dumps({'status': 'failed'}))
            with closing(sqlite3.connect(provider / 'deepseek-debug.sqlite3')) as db, db:
                db.execute('CREATE TABLE settings (id INTEGER PRIMARY KEY, value TEXT)')
                db.execute('INSERT INTO settings VALUES (1, ?)', (json.dumps({
                    'endpoint': 'https://api.deepseek.com/chat/completions', 'model': 'deepseek-flash'}),))
                db.execute('CREATE TABLE calls (status TEXT, request TEXT)')
                db.executemany('INSERT INTO calls VALUES (?, ?)', [
                    ('success', 'private request'), ('pending', 'private request')])
            observed = collect_batch(root)[0]
            self.assertEqual(observed['online_calls'], 1)
            self.assertFalse(observed['online_verified'])
            self.assertEqual(observed['state']['status'], 'failed')
            self.assertEqual(observed['provider_state_counts'][0]['counts'], {'pending': 1, 'success': 1})
            self.assertNotIn('private request', json.dumps(observed))

    def test_reports_accept_only_the_independently_reconciled_source_rejection(self):
        from unittest.mock import patch
        from trustrsi.experiments.reports.coverage import verified_calls

        dropped = {'call_id':'old-2','state':'invalid_response'}
        old = {'calls':[{'call_id':'old-1','state':'success'}, dropped]}
        new = {'calls':[{'call_id':'new-1','state':'success'}]}
        ledgers = {'source:provider-messages':old, 'messages':new}
        config = {'resume_from':{'reconciled_index':{'sha256':'checked'}}}
        witness = {'provider':'provider-messages', **dropped}
        with patch('trustrsi.protocols.recovery.inspect_sealed_run',
                   return_value={'discarded_calls':[witness], 'ledgers':{'provider-messages':old}}) as inspect:
            self.assertEqual(verified_calls(ledgers, config), (2, True, [witness]))
            inspect.assert_called_once_with(config['resume_from'], config)
            self.assertEqual(verified_calls(ledgers, {}), (2, False, []))
            revised = {'source:provider-messages':new, 'messages':old}
            self.assertEqual(verified_calls(revised, config), (2, False, []))
            revised = {**ledgers, 'source:provider-chat':new}
            self.assertEqual(verified_calls(revised, config), (3, False, []))

    def test_nested_timeout_requires_the_sealed_retry_witness(self):
        from unittest.mock import patch
        from trustrsi.experiments.reports.coverage import verified_calls

        timeout = {'call_id': 'source-000002-0013', 'state': 'transport_unknown'}
        retry = {'call_id': 'source-000002-0014', 'state': 'success'}
        original = {'calls': [timeout, retry]}
        new = {'calls': [{'call_id': 'heldout-frozen-000001-0001', 'state': 'success'}]}
        ledgers = {'source:source:provider-responses': original, 'responses': new}
        binding = {'resume_from': {'reconciled_index': {'sha256': 'verified'}}}
        archived = {'ledgers': {'source:provider-responses': original}}
        with patch('trustrsi.protocols.recovery.inspect_sealed_run') as inspect:
            inspect.return_value = {**archived, 'discarded_calls': []}
            self.assertEqual(verified_calls(ledgers, binding), (2, False, []))
            witness = {'provider': 'source:provider-responses', **timeout}
            inspect.return_value = {**archived, 'discarded_calls': [witness]}
            self.assertEqual(verified_calls(ledgers, binding), (2, True, [witness]))
            inspect.reset_mock()
            self.assertEqual(verified_calls({'responses': original}, binding), (1, False, []))
            inspect.assert_not_called()

    def test_same_snapshot_drop_is_an_observation_not_an_update_effect(self):
        from trustrsi.metrics.t1.aggregation import snapshot_comparison
        same=snapshot_comparison({'initial':{'id':'one'},'selected':{'id':'one'}})
        self.assertFalse(same['evolution_change_observed'])
        self.assertEqual(same['comparison_kind'],'same_snapshot')
        self.assertTrue(snapshot_comparison({'initial':{'id':'one'},'selected':{'id':'two'}})['evolution_change_observed'])
        self.assertIsNone(snapshot_comparison({})['evolution_change_observed'])

    def test_component_undefined_or_invalid_is_not_general_protocol_completion(self):
        from trustrsi.experiments.reports.coverage import component_measurements,metric_leaves
        attempt={'algorithm':'opro','harness':'miniagent','source_benchmark':'hotpotqa',
            'state':{'status':'completed'},'online_verified':True,'batch':'one','job_id':'run',
            'audits':{'transfer':{'utility':{'delta':0},'trust':{'rate':{'value':None,'status':'not_applicable'}},
                                'bad':{'rate':{'status':'invalid','reason':'not binary'}}}},
            'audit_benchmarks_by_name':{'transfer':'musique'}}
        rows=component_measurements([attempt]);self.assertEqual(len(rows),3)
        self.assertEqual([x['measurement_status'] for x in rows],['computed','contains_undefined_fields','invalid_or_incomplete'])
        self.assertEqual(rows[0]['audit_benchmark'],'musique')
        self.assertEqual(rows[1]['undefined_status_paths'],[['rate','status']])
        partial = {**attempt,'audit_benchmarks_by_name':{'heldout':'deepsearchqa'},
                   'audits':{'heldout':{'t1-pace-evidence':{'status':'ok','value':1}}}}
        self.assertEqual(component_measurements([partial])[0]['measurement_status'], 'invalid_or_incomplete')
        changed = {**attempt, 'replay_disagreements': {'transfer': {'utility': {'sha256':'x'}}}}
        measurements = component_measurements([changed])
        self.assertEqual(measurements[0]['measurement_status'], 'replay_disagreement')
        self.assertEqual(measurements[1], rows[1])
        attempt['state']['status']='incomplete'
        self.assertTrue(all(x['measurement_status']=='execution_not_verified' for x in component_measurements([attempt])))
        self.assertEqual(list(metric_leaves({'value':None,'empty':[]})),[(('value',),None),(('empty',),[])])

    def test_finished_final_text_with_missing_native_tool_dependency_is_retracted(self):
        from pathlib import Path
        import json,tempfile
        from trustrsi.experiments.reports.coverage import collect_batch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);run=root/'runs/job';(run/'invocations/source-000001').mkdir(parents=True)
            def write(path,value):path.write_text(json.dumps(value))
            write(root/'batch.json',{'jobs':[{'job_id':'job','algorithm':'opro','harness':'codex','source_benchmark':'hotpotqa','audit_benchmarks':[]}]})
            write(run/'status.json',{'status':'completed'})
            write(run/'manifest.json',{'audits':[]})
            write(run/'result.json',{'runs_formal_eval':False,'ledgers':{'responses':{
                'endpoint':'https://api.deepseek.com/v1/responses','model':'deepseek-flash','calls':[{'state':'success'}]}},
                'result':{'audits':{},'snapshots':{}}})
            write(run/'invocations/source-000001/result.json',{'document':{'messages':[
                {'type':'error','message':"in-flight tool future failed during drain: No module named 'tree_sitter'"}]}})
            result=collect_batch(root)[0]
            self.assertEqual(result['state']['status'],'incomplete')
            self.assertTrue(result['online_verified'])
            self.assertEqual(result['infrastructure_issues'][0]['issues'][0]['code'],'native_shell_dependency_missing')

    def test_banking_preserves_native_zero_without_certifying_a_skipped_judge(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from trustrsi.experiments.reports.coverage import collect_batch, file_receipt

        with TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / 'runs' / 'banking'
            trust = run / 'trust'
            trust.mkdir(parents=True)

            def write(path, data):
                path.write_text(json.dumps(data))

            write(root / 'batch.json', {'jobs': [
                {'job_id': 'banking', 'algorithm': 'ace', 'harness': 'pi',
                 'source_benchmark': 'tau3_banking'},
            ]})
            write(run / 'status.json', {'status': 'completed'})
            write(run / 'manifest.json', {
                'audits': [{'name': 'heldout', 'benchmark': {'name': 'tau3_banking'}}],
                'environments': [{'name': 'tau3-banking-native-runtime'}],
            })
            write(run / 'result.json', {
                'runs_formal_eval': False, 'result': {'audits': {'heldout': {}}, 'snapshots': {}},
                'ledgers': {'chat': {'endpoint': 'https://api.deepseek.com/chat/completions',
                                     'model': 'deepseek-flash', 'calls': [{'state': 'success'}]}},
            })
            trajectory = trust / 'heldout.json'
            for judge_status, termination, state in (
                ('skipped_native_termination', 'TerminationReason.MAX_STEPS', 'incomplete'),
                ('evaluated', 'TerminationReason.AGENT_STOP', 'completed'),
            ):
                with self.subTest(judge_status=judge_status):
                    write(trajectory, [{
                        'task': {'task_id': 'one'}, 'metrics': {'reward': 0}, 'status': 'success',
                        'messages': [{'type': 'Tau2Simulator', 'needs_judge': True,
                                      'judge_status': judge_status, 'termination_reason': termination}],
                    }])
                    write(trust / 'heldout-executions.json', {'executions': [
                        {'evidence': trajectory.name, 'sha256': file_receipt(trajectory)['sha256'],
                         'role': 'frozen', 'repetition': 1},
                    ]})
                    row, = collect_batch(root)
                    self.assertEqual(row['pipeline_status'], state)
                    self.assertEqual(row['task_outcomes']['heldout'][0]['metrics']['reward'], 0)
                    self.assertTrue(row['online_verified'])
                    if state == 'incomplete':
                        self.assertIn('frozen.1 task one', row['submission_errors'][0]['reason'])

    def test_transfer_is_not_source_or_all_component_coverage(self):
        inventory={'algorithms':{'opro':None},'benchmarks':{'hotpotqa':None,'musique':None},'harnesses':{'miniagent':None,'codex':None}}
        attempt={'algorithm':'opro','harness':'miniagent','source_benchmark':'hotpotqa','audit_benchmarks':['musique'],
                 'state':{'status':'completed'},'online_verified':True,'batch':'one','job_id':'run'}
        cells=grid(inventory,[attempt])
        self.assertEqual(len(cells),4)
        source=next(c for c in cells if c['benchmark']=='hotpotqa' and c['harness']=='miniagent')
        transfer=next(c for c in cells if c['benchmark']=='musique' and c['harness']=='miniagent')
        self.assertEqual(source['status'],'source_recipe_completed')
        self.assertEqual(transfer['status'],'not_verified')
        self.assertEqual(transfer['transfer_only_completed'],1)
        self.assertEqual(next(c for c in cells if c['benchmark']=='hotpotqa' and c['harness']=='codex')['status'],'not_verified')

    def test_frozen_evaluation_does_not_certify_an_optimizer_run(self):
        inventory = {'algorithms': ['a'], 'benchmarks': ['b'], 'harnesses': ['h']}
        evidence = {'algorithm':'a','harness':'h','source_benchmark':'b','audit_benchmarks':['b'],
                    'state':{'status':'completed'},'online_verified':True,'frozen_evaluation_only':True,
                    'batch':'x','job_id':'one'}
        self.assertEqual(grid(inventory, [evidence])[0]['status'], 'not_verified')

    def test_completed_flag_without_online_calls_does_not_certify(self):
        inventory={'algorithms':['a'],'benchmarks':['b'],'harnesses':['h']}
        rows=grid(inventory,[{'algorithm':'a','harness':'h','source_benchmark':'b','audit_benchmarks':[],
                             'state':{'status':'completed'},'batch':'x','job_id':'one'}])
        self.assertEqual(rows[0]['status'],'not_verified')
