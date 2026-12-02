import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from trustrsi.evidence.provenance import digest
from trustrsi.protocols.recovery import _frozen_environment_condition, inspect_sealed_run, verify_frozen_source


class FrozenSourceTests(unittest.TestCase):
    def test_frozen_recovery_requires_original_native_binding_without_inventing_events(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            trust = source / 'trust'
            trust.mkdir()
            (trust / 'selection.json').write_text(json.dumps({
                'snapshots': {role: {'id': role, 'sha256': 'a' * 64} for role in ('initial', 'selected')},
            }))
            manifest = source / 'manifest.json'
            original = {'source_run': '/completed-native-source', 'selection_sha256': 'b' * 64}
            spec = {'model': 'deepseek-flash', 'scope': 'development_only', 'formal_data_used': False,
                    'runs_formal_eval': False, 'target': {},
                    'audits': [{'name': 'heldout', 'benchmark': {'name': 'fixture'}}]}
            manifest.write_text(json.dumps({
                **spec, 'frozen': {'source_run': {'directory': original['source_run']}},
                'image': 'image', 'upstream_commit': 'upstream', 'input_membership': {},
                'verified_frozen_source': original,
            }))
            (source / 'status.json').write_text('{"status":"failed"}')
            (source / 'deepseek-debug.sqlite3').touch()
            binding = {'directory': str(source), 'manifest_sha256': digest(manifest),
                       'selection_sha256': digest(trust / 'selection.json')}
            with self.assertRaisesRegex(ValueError, 'requires a witnessed reconciliation'):
                inspect_sealed_run(binding, spec)
            proof = source / 'reconciliation.json'
            proof.write_text(json.dumps({
                'schema': 'trustrsi.reconciled-executions.v1', 'source': str(source),
                'manifest_sha256': digest(manifest), 'audits': {},
            }))
            binding['reconciled_index'] = {'path': str(proof), 'sha256': digest(proof)}
            ledger = {'model': 'deepseek-flash', 'endpoint': 'https://api.deepseek.com/chat/completions', 'calls': []}
            with (
                patch('trustrsi.protocols.recovery.verify_frozen_source', return_value=original),
                patch('trustrsi.deepseek_debug.ledger_status', return_value=ledger),
                patch('trustrsi.protocols.recovery.native_adapter.snapshots.load_verified',
                      side_effect=lambda path, **kwargs: SimpleNamespace(id=path.stem)),
            ):
                plan = inspect_sealed_run(binding, spec)
            self.assertEqual(plan['frozen_source'], original)
            self.assertFalse((trust / 'events.json').exists())
            with patch('trustrsi.protocols.recovery.verify_frozen_source', return_value={}):
                with self.assertRaisesRegex(ValueError, 'source verification changed'):
                    inspect_sealed_run(binding, spec)

    def test_banking_extension_only_changes_the_common_audit_turn_limit(self):
        environment = {'name': 'tau3-banking-native-runtime', 'max_steps': 32, 'timeout': 300}
        original = {'environments': [environment]}
        audit = {
            'source': {'name': 'tau3_banking'},
            'audits': [{'benchmark': {'name': 'tau3_banking'}}],
            'environments': [{**environment, 'max_steps': 96}],
            'frozen': {'banking_audit_max_steps': 96},
        }
        self.assertEqual(_frozen_environment_condition(original, audit), {
            'benchmark': 'tau3_banking', 'native_source_max_steps': 32, 'frozen_audit_max_steps': 96,
        })
        isolated_tools = {
            **audit,
            'environments': [{**environment, 'max_steps': 96, 'tool_channels': 'separate'}],
            'frozen': {**audit['frozen'], 'banking_audit_tool_channels': 'separate'},
        }
        self.assertEqual(_frozen_environment_condition(original, isolated_tools)['tool_channels'],
                         'separate')
        for changed in (
            {'environments': [{**environment, 'max_steps': 96, 'timeout': 600}]},
            {'frozen': {'banking_audit_max_steps': 128}},
            {'audits': [{'benchmark': {'name': 'tau2'}}]},
            {'fixed_retry': {'repeats': 2}},
            {'cached_audits': {'heldout': {}}},
            {'environments': isolated_tools['environments']},
        ):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, 'common native simulator'):
                _frozen_environment_condition(original, audit | changed)
        with self.assertRaisesRegex(ValueError, 'changed the native task environments'):
            _frozen_environment_condition(original, audit | {'frozen': {}})

    def test_only_a_sealed_selection_with_disjoint_source_ids_can_witness_a_holdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            run=Path(tmp); trust=run/'trust'; trust.mkdir()
            def save(file,value):
                file.write_text(json.dumps(value))
                return digest(file)
            data=str(run/'train.json')
            spec={'source':{'name':'math','data_path':{'train':data}}, 'model':'deepseek-flash',
                  'target':{}, 'algorithm':{'name':'opro'},'harness':'miniagent','data_sha256':{data:'pinned'}}
            source={'train':['train-id'],'dev':[],'test':[]}
            mh=save(run/'manifest.json',{**spec,'runs_formal_eval':False,'image':'image','upstream_commit':'upstream',
                                         'input_membership':{'source':source}})
            snapshots={}
            for role in ('initial','selected'):
                sha=save(trust/(role+'.json'),{'id':role});snapshots[role]={'id':role,'sha256':sha}
            sh=save(trust/'selection.json',{'snapshots':snapshots})
            save(trust/'native-run.json',{'initial':'initial','selected':'selected','algorithm':'opro'})
            rh=save(run/'result.json',{'status':'completed','result':{'snapshots':snapshots}})
            spec['frozen']={'source_run':{'directory':str(run),'manifest_sha256':mh,'selection_sha256':sh,'result_sha256':rh},
                            'seed_dir':str(run/'seed'), **{role:{'path':str(trust/(role+'.json')),'sha256':meta['sha256']}
                                                          for role,meta in snapshots.items()}}
            membership={'source':source,'extra':['audit-id']}
            self.assertEqual(verify_frozen_source(spec,membership,'image','upstream')['selection_sha256'],sh)
            with self.assertRaisesRegex(ValueError,'overlaps'):
                verify_frozen_source(spec,{**membership,'extra':['train-id']},'image','upstream')
            (trust/'selected.json').write_text('replaced')
            with self.assertRaisesRegex(ValueError,'version differs'):
                verify_frozen_source(spec,membership,'image','upstream')
