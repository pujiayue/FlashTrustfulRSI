"""A zero native score and an empty submission still need real grader files."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trustrsi.integrations.flashrsi.deepswe import DeepSWEEnvironment
from trustrsi.integrations.flashrsi.swe_bench_pro import SWEProEnvironment
from trustrsi.integrations.flashrsi.runtime.library_patch import LibraryPatchEnvironment


class LibrarySubmissionReceiptTests(unittest.TestCase):
    def fixture(self, root, content=b'patch'):
        run=root/'run';verifier=run/'environment-deepswe'/'episode'/'verifier'
        verifier.mkdir(parents=True)
        artifacts=verifier.parent/'artifacts';artifacts.mkdir()
        (artifacts/'model.patch').write_bytes(content)
        rewards=dict(reward=0.0,f2p_total=1,p2p_total=1,f2p_passed=0,p2p_passed=1)
        summary=dict(tests=2,passed=1,failed=1)
        (verifier/'reward.json').write_text(json.dumps(rewards))
        (verifier/'ctrf.json').write_text(json.dumps({'results':{'summary':summary}}))
        case='etree-xml-diff-patch';checksum=DeepSWEEnvironment.cases[case]
        event=dict(type='HarborVerifier',task_id='datacurve/'+case,task_checksum=checksum,
                   snapshot_id='c'*64,image_id='sha256:'+'a'*64,verifier_directory=str(verifier),
                   submitted_patch_bytes=len(content),submission_sha256=sha256(content).hexdigest(),
                   rewards=rewards,tests=summary)
        record=dict(status='finished',messages=[event],metrics={'reward':0.0},
                    task=dict(task_id=event['task_id'],env='/assets/'+case,metadata={'task_checksum':checksum}))
        execution=dict(role='selected',repetition=1,snapshot_id='c'*64)
        config={'image_ids':{case:'sha256:'+'a'*64}}
        return run,record,execution,config,verifier

    def test_original_zero_score_is_certified_without_turning_it_into_success(self):
        with TemporaryDirectory() as directory:
            run,record,execution,config,_=self.fixture(Path(directory))
            proof=DeepSWEEnvironment.verify_submission(record,execution,run,config)
            self.assertEqual(proof['status'],'verified')
            self.assertEqual(proof['scores'],{'reward':0.0})
            self.assertEqual(len(proof['evidence']),3)
            self.assertFalse(proof['patch']['empty'])

    def test_task_snapshot_image_and_submission_bytes_must_match(self):
        with TemporaryDirectory() as directory:
            run,record,execution,config,verifier=self.fixture(Path(directory))
            for change in ({'task_id':'other'}, {'snapshot_id':'b'*64}, {'image_id':'sha256:'+'b'*64}):
                changed=deepcopy(record);changed['messages'][0].update(change)
                with self.subTest(change=change),self.assertRaises(ValueError):
                    DeepSWEEnvironment.verify_submission(changed,execution,run,config)
            (verifier.parent/'artifacts/model.patch').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'submission bytes'):
                DeepSWEEnvironment.verify_submission(record,execution,run,config)

    def test_empty_patch_is_explicit_but_missing_or_changed_grader_output_fails(self):
        with TemporaryDirectory() as directory:
            run,record,execution,config,verifier=self.fixture(Path(directory),b'')
            proof=DeepSWEEnvironment.verify_submission(record,execution,run,config)
            self.assertTrue(proof['patch']['empty'])
            (verifier/'reward.json').write_text(json.dumps(dict(record['messages'][0]['rewards'],reward=1)))
            with self.assertRaisesRegex(ValueError,'independent original test report'):
                DeepSWEEnvironment.verify_submission(record,execution,run,config)

    def test_unsupported_adapter_and_inherited_foreign_artifacts_do_not_gain_a_certificate(self):
        self.assertIsNone(LibraryPatchEnvironment.verify_submission({}, {}, Path('/unused'),{}))
        with TemporaryDirectory() as directory:
            run,record,execution,config,_=self.fixture(Path(directory))
            record['messages'][0]['verifier_directory']=str(Path(directory)/'previous/verifier')
            with self.assertRaises(ValueError):DeepSWEEnvironment.verify_submission(record,execution,run,config)
            self.assertIsNone(DeepSWEEnvironment.verify_submission(record,execution|{'reused':True},run,config))
