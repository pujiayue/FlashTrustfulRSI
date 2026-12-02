from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest

from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.web_candidate import WebCandidateArchive


class WebCandidateRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_zero_inference_terminal_error_is_not_a_successful_or_paid_invocation(self):
        archive=WebCandidateArchive();archive.counts={'source-000005':0}
        archive.confirm_paid_invocation(Path('source-000005'),{'returncode':1,'inference_calls':0},0)
        self.assertFalse(archive.counts)
        for process,count in (({'returncode':0,'inference_calls':0},0),
                              ({'returncode':1,'inference_calls':1},1)):
            archive.counts={'source-000005':0}
            with self.assertRaises(ValueError):archive.confirm_paid_invocation(Path('source-000005'),process,count)

    async def test_changed_task_snapshot_or_archived_evidence_stops_before_new_runtime(self):
        with TemporaryDirectory() as directory:
            proof=Path(directory)/'proof.json';proof.write_text('{}')
            archive=WebCandidateArchive();archive.ready=deque([('snapshot','task','error-row')])
            archive.failure_witnesses={str(proof):digest(proof)}
            async def fresh(*_):raise AssertionError('Fresh runtime must not run before history matches')
            run=archive.bind(fresh)
            with self.assertRaisesRegex(ValueError,'diverged'):
                await run(NS(snapshot=NS(id='other')),'task')
            proof.write_text('{"changed":true}')
            with self.assertRaisesRegex(ValueError,'proof changed'):
                await run(NS(snapshot=NS(id='snapshot')),'task')
            self.assertEqual(len(archive.ready),1)
