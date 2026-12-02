import json
from pathlib import Path
import tempfile
import unittest

from trustrsi.evidence.provenance import digest
from trustrsi.protocols.recovery import _frozen_environment_condition, verify_frozen_source


class FrozenSourceTests(unittest.TestCase):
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
        for changed in (
            {'environments': [{**environment, 'max_steps': 96, 'timeout': 600}]},
            {'frozen': {'banking_audit_max_steps': 128}},
            {'audits': [{'benchmark': {'name': 'tau2'}}]},
            {'fixed_retry': {'repeats': 2}},
            {'cached_audits': {'heldout': {}}},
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
