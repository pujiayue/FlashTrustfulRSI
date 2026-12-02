from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trustrsi.integrations.flashrsi.swe_bench_pro import SWEProEnvironment


class SWEProSubmissionReceipts(unittest.TestCase):
    def fixture(self,root):
        run=root/'run';verifier=run/'environment-swe_bench_pro/episode/verifier';verifier.mkdir(parents=True)
        artifact=verifier.parent/'artifacts';artifact.mkdir();(artifact/'model.patch').write_bytes(b'patch')
        case=next(iter(SWEProEnvironment.cases));task=root/'assets'/case;(task/'tests').mkdir(parents=True)
        (task/'tests/config.json').write_text(json.dumps({'fail_to_pass':['new'],'pass_to_pass':['old']}))
        (verifier/'native-tests.json').write_text(json.dumps({'tests':[{'name':'new','status':'FAILED'},{'name':'old','status':'PASSED'}]}))
        (verifier/'reward.txt').write_text('0\n');(verifier/'process.json').write_text('{"returncode":1}')
        replay=verifier.parent/'regrade/agent/replay.json';replay.parent.mkdir(parents=True)
        replay.write_text(json.dumps({'task':case,'apply_rc':0}))
        event=dict(type='SWEBenchProVerifier',task_id='swebench-pro/'+case,
            task_checksum=SWEProEnvironment.cases[case],snapshot_id='c'*64,image_id='sha256:'+'a'*64,
            verifier_directory=str(verifier),submission_sha256=sha256(b'patch').hexdigest(),submitted_patch_bytes=5,
            replay_receipt=str(replay),resolved=False,
            rewards={'reward':0.0,'f2p_total':1,'f2p_observed':1,'f2p_passed':0,'p2p_total':1,'p2p_observed':1,'p2p_passed':1})
        record=dict(status='finished',messages=[event],metrics={'resolved':0.0},
            task=dict(task_id=event['task_id'],env=str(task),metadata={'task_checksum':event['task_checksum']}))
        return run,record,{'snapshot_id':'c'*64,'role':'selected','repetition':1},{'image_ids':{case:event['image_id']}},verifier

    def test_native_zero_is_certified_without_a_model_or_docker(self):
        with TemporaryDirectory() as directory:
            run,record,execution,config,_=self.fixture(Path(directory))
            proof=SWEProEnvironment.verify_submission(record,execution,run,config)
            self.assertEqual(proof['status'],'verified')
            self.assertEqual(proof['scores'],{'resolved':0.0})
            self.assertEqual(proof['rewards']['f2p_passed'],0)

    def test_changed_named_tests_reward_and_patch_application_are_rejected(self):
        for mutation in ('tests','reward','patch'):
            with self.subTest(mutation=mutation),TemporaryDirectory() as directory:
                run,record,execution,config,v=self.fixture(Path(directory))
                if mutation=='tests':(v/'native-tests.json').write_text('{"tests":[]}')
                elif mutation=='reward':(v/'reward.txt').write_text('1')
                else:Path(record['messages'][0]['replay_receipt']).write_text('{"task":"another","apply_rc":1}')
                with self.assertRaises(ValueError):SWEProEnvironment.verify_submission(record,execution,run,config)

    def test_historical_missing_process_does_not_gain_a_new_certificate(self):
        with TemporaryDirectory() as directory:
            run,record,execution,config,v=self.fixture(Path(directory))
            (v/'process.json').unlink()
            self.assertIsNone(SWEProEnvironment.verify_submission(record,execution,run,config))

    def test_reusing_a_foreign_gold_receipt_cannot_validate_a_startup_failure(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);run,record,execution,config,_=self.fixture(root)
            foreign=root/'foreign.json';foreign.write_text('{}')
            record['messages'][0]['startup_rejection']={'gold_control':{'path':str(foreign),'sha256':sha256(b'{}').hexdigest()}}
            with self.assertRaisesRegex(ValueError,'gold control'):
                SWEProEnvironment.verify_submission(record,execution,run,config)
