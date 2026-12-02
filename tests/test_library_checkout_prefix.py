from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import subprocess

from trustrsi.integrations.flashrsi.library_checkout import LibraryCheckoutPrefix, checkout_stop, source_config_matches
from unittest.mock import patch
from trustrsi.integrations.flashrsi.runtime.library_files import LIMITS


class LibraryCheckoutPrefixTests(unittest.IsolatedAsyncioTestCase):
    def state(self, command):
        return dict(status='failed', error_type='TimeoutExpired', error=str(subprocess.TimeoutExpired(command,90)))

    def test_only_unmounted_declared_task_start_timeout_is_replayable(self):
        name='trustrsi-library-'+'a'*32
        command=['docker','run','-d','--name',name,'--pull=never',*LIMITS,'--entrypoint','sleep','sha256:pinned','1800']
        self.assertEqual(checkout_stop(self.state(command),['sha256:pinned']),name)
        for changed in (command[:6]+['-v','/foreign:/app']+command[6:], command[:-2]+['sha256:wrong','1800'],
                        ['docker','exec',*command[2:]], command[:4]+['someone-else']+command[5:]):
            with self.assertRaises(ValueError):checkout_stop(self.state(changed),['sha256:pinned'])

    async def test_replay_does_not_advance_or_call_runtime_on_wrong_task(self):
        prefix=LibraryCheckoutPrefix.__new__(LibraryCheckoutPrefix)
        task=SimpleNamespace(task_id='expected')
        prefix.ready=deque([('old',task,'saved-zero-score')]);prefix.used=[];prefix.witnesses={}
        observed=[]
        async def runtime(agent,task):observed.append(task);return 'fresh'
        run=prefix.bind(runtime);agent=SimpleNamespace(snapshot=SimpleNamespace(id='old'))
        with self.assertRaisesRegex(ValueError,'order changed'):await run(agent,'different')
        self.assertEqual(await run(agent,task),'saved-zero-score')
        self.assertEqual(observed,[])
        self.assertEqual(await run(agent,'new'),'fresh');self.assertEqual(observed,['new'])

    async def test_changed_evidence_prevents_reusing_a_cached_score(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/'receipt';path.write_text('changed')
            prefix=LibraryCheckoutPrefix.__new__(LibraryCheckoutPrefix)
            prefix.ready=deque([('old','expected','saved')]);prefix.used=[];prefix.witnesses={str(path):'0'*64}
            async def runtime(*args):self.fail('No inference during cached replay')
            with self.assertRaisesRegex(ValueError,'evidence changed'):
                await prefix.bind(runtime)(SimpleNamespace(snapshot=SimpleNamespace(id='old')),'expected')
            self.assertEqual(len(prefix.ready),1)

    def test_pending_worker_reply_prevents_completion(self):
        prefix=LibraryCheckoutPrefix.__new__(LibraryCheckoutPrefix)
        prefix.ready=[];prefix.used=['task'];prefix.expected=1;prefix.worker_replies={'text-worker-00000001':None}
        with self.assertRaisesRegex(ValueError,'must be consumed'):prefix.verify_history(Path('/not-read'))

    def test_claude_configuration_permits_only_the_original_shell_denial_overlay(self):
        config={'tools':['Read'],'allowed_tools':['Read']}
        row={'messages':[{'type':'RunConfig','snapshot_id':'old','config':config}]}
        expected={**row['messages'][0], 'config':{**config,'disallowed_tools':['Bash']}}
        with patch('trustrsi.integrations.flashrsi.library_checkout.recorded_config',return_value=expected):
            self.assertTrue(source_config_matches(row,{},'claude_code'))
            self.assertFalse(source_config_matches(row,{},'miniagent'))
        expected['config']['allowed_tools']=['Read','Bash']
        with patch('trustrsi.integrations.flashrsi.library_checkout.recorded_config',return_value=expected):
            self.assertFalse(source_config_matches(row,{},'claude_code'))
