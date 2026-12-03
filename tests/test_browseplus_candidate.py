"""A source archive never consumes another task's grade or changed evidence."""
from collections import deque
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest

from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.browseplus_candidate import _BrowsePlusArchive, _matches_codex_answer


class BrowsePlusCandidateTests(unittest.IsolatedAsyncioTestCase):
    async def test_archived_task_and_snapshot_must_match_before_consumption(self):
        archive = _BrowsePlusArchive.__new__(_BrowsePlusArchive)
        task = NS(task_id='source')
        trajectory = NS(task=task)
        archive.pending = deque([('initial',trajectory,[])])
        calls = []
        async def live(agent, task):
            calls.append(task)
            return 'live'
        replay = archive.bind(live)
        for agent, other in ((NS(snapshot=NS(id='child')),task),
                             (NS(snapshot=NS(id='initial')),NS(task_id='heldout'))):
            with self.assertRaisesRegex(ValueError,'task or snapshot'):
                await replay(agent,other)
            self.assertEqual(len(archive.pending),1)
        self.assertIs(await replay(NS(snapshot=NS(id='initial')),task),trajectory)
        self.assertEqual(calls,[])
        self.assertEqual(await replay(NS(snapshot=NS(id='child')),task),'live')
        self.assertEqual(calls,[task])

    async def test_mutated_evidence_is_rejected_before_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'trajectory.json'
            path.write_text('original')
            task = NS(task_id='source')
            archive = _BrowsePlusArchive.__new__(_BrowsePlusArchive)
            archive.pending = deque([('initial',NS(task=task),[{'path':str(path),'sha256':digest(path)}])])
            path.write_text('modified')
            with self.assertRaisesRegex(ValueError,'receipt changed'):
                await archive.bind(None)(NS(snapshot=NS(id='initial')),task)
            self.assertEqual(len(archive.pending),1)

    def test_zero_call_failure_is_distinct_from_missing_receipts(self):
        archive = _BrowsePlusArchive.__new__(_BrowsePlusArchive)
        archive.counts = {'source-000007':0}
        process = {'returncode':0,'wire_errors':[],'inference_calls':0}
        archive.confirm_paid_invocation(Path('source-000007'),process,0)
        with self.assertRaisesRegex(ValueError,'counts changed'):
            archive.confirm_paid_invocation(Path('source-000008'),process,0)

    def test_codex_grade_requires_its_complete_terminal_provider_answer(self):
        item = {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Answer'}]}
        reply = {'object': 'response', 'id': 'response-id', 'model': 'deepseek-flash', 'status': 'completed',
                 'output': [item]}
        self.assertTrue(_matches_codex_answer(reply, 'Answer\n'))
        self.assertFalse(_matches_codex_answer(reply, 'Different answer'))
        self.assertFalse(_matches_codex_answer({**reply, 'output': [item, {'type': 'function_call'}]}, 'Answer'))
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            _matches_codex_answer({**reply, 'status': 'incomplete'}, 'Answer')
