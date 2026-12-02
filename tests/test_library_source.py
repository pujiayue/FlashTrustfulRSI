from collections import deque
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.library_source import LibraryGradingPrefix, verified_reference


class LibraryGradingRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_missing_or_changed_regrade_proof_is_not_a_task_zero(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/'result.json';path.write_text('{"score":0}')
            reference={'path':str(path),'sha256':digest(path)}
            self.assertEqual(verified_reference(reference)[1],{'score':0})
            path.write_text('{"score":1}')
            with self.assertRaisesRegex(ValueError,'proof changed'):
                verified_reference(reference)

    async def test_only_exact_original_tasks_and_snapshots_reuse_rows(self):
        prefix=LibraryGradingPrefix.__new__(LibraryGradingPrefix)
        first,second=object(),object()
        tasks=[SimpleNamespace(task_id=name) for name in ('task-a','task-b','task-c')]
        prefix.ready=deque([('snapshot',tasks[0],first),('snapshot',tasks[1],second)])
        prefix.witnesses={};prefix.used=[]
        called=[]
        async def fresh(agent,task):called.append(task);return 'fresh'
        run=prefix.bind(fresh)
        with self.assertRaisesRegex(ValueError,'diverged'):
            await run(SimpleNamespace(snapshot=SimpleNamespace(id='other')),tasks[0])
        self.assertEqual(len(prefix.ready),2)
        agent=SimpleNamespace(snapshot=SimpleNamespace(id='snapshot'))
        self.assertIs(await run(agent,tasks[0]),first)
        self.assertIs(await run(agent,tasks[1]),second)
        self.assertEqual(await run(agent,tasks[2]),'fresh')
        self.assertEqual(called,[tasks[2]])

    async def test_tampered_ledger_or_patch_prevents_reuse(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/'patch';path.write_text('original')
            prefix=LibraryGradingPrefix.__new__(LibraryGradingPrefix)
            prefix.ready=deque([('snapshot','task','row')]);prefix.used=[]
            prefix.witnesses={str(path):digest(path)}
            path.write_text('changed')
            with self.assertRaisesRegex(ValueError,'evidence changed'):
                await prefix.bind(None)(SimpleNamespace(snapshot=SimpleNamespace(id='snapshot')),'task')
            self.assertEqual(len(prefix.ready),1)

    def test_unconsumed_source_or_divergent_native_history_cannot_certify(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);(root/'events.json').write_text('[{"sequence":9}]')
            prefix=LibraryGradingPrefix.__new__(LibraryGradingPrefix)
            prefix.ready=deque();prefix.used=['one','two'];prefix.old_events=[{'sequence':1}]
            with self.assertRaisesRegex(ValueError,'history diverged'):
                prefix.verify_history(root)
            self.assertFalse((root/'continued-prefix.json').exists())
            prefix.ready.append('missing')
            with self.assertRaisesRegex(ValueError,'not consumed'):
                prefix.verify_history(root)
