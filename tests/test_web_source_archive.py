"""Shared archive hooks must never repeat or silently accept changed old work."""
from collections import Counter, deque
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.web_source_archive import WebSourceArchive


class WebSourceArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_reuses_a_witnessed_row_then_forwards_only_new_work(self):
        with tempfile.TemporaryDirectory() as temporary:
            witness = Path(temporary) / 'original.json'
            witness.write_text('original')
            archive = WebSourceArchive()
            archive.ready = deque([('snapshot', 'old task', 'old graded row')])
            archive.witnesses = {str(witness): digest(witness)}
            runtime = AsyncMock(return_value='new graded row')
            run = archive.bind(runtime)
            agent = SimpleNamespace(snapshot=SimpleNamespace(id='snapshot'))
            self.assertEqual(await run(agent, 'old task'), 'old graded row')
            runtime.assert_not_awaited()
            self.assertEqual(await run(agent, 'new task'), 'new graded row')
            runtime.assert_awaited_once_with(agent, 'new task')

    async def test_changed_snapshot_or_witness_cannot_consume_the_old_row(self):
        with tempfile.TemporaryDirectory() as temporary:
            witness = Path(temporary) / 'original.json'
            witness.write_text('original')
            archive = WebSourceArchive()
            archive.ready = deque([('snapshot', 'task', 'row')])
            archive.witnesses = {str(witness): digest(witness)}
            runtime = AsyncMock()
            run = archive.bind(runtime)
            with self.assertRaises(ValueError):
                await run(SimpleNamespace(snapshot=SimpleNamespace(id='different')), 'task')
            witness.write_text('changed')
            with self.assertRaises(ValueError):
                await run(SimpleNamespace(snapshot=SimpleNamespace(id='snapshot')), 'task')
            self.assertEqual(len(archive.ready), 1)
            runtime.assert_not_awaited()

    def test_paid_invocation_must_match_once_and_have_no_wire_error(self):
        archive = WebSourceArchive()
        folder = Path('source-000001')
        archive.counts = Counter({folder.name: 2})
        process = {'inference_calls': 2, 'returncode': 0}
        archive.confirm_paid_invocation(folder, process, 2)
        with self.assertRaises(ValueError):
            archive.confirm_paid_invocation(folder, process, 2)
        archive.counts[folder.name] = 2
        with self.assertRaises(ValueError):
            archive.confirm_paid_invocation(folder, {**process, 'wire_errors': ['error']}, 2)
