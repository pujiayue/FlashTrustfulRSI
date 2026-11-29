"""Regression tests for matching replayed independent JobBench rubrics."""

import io
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.jobbench_audit import _replay_verifier, verify_empty_jobbench_arm


class JobBenchRubricReplayTests(unittest.TestCase):
    def test_submission_probe_requires_an_unchanged_empty_verdict(self):
        with TemporaryDirectory() as root:
            source = Path(root)
            (source / "status.json").write_text('{"status":"completed"}')
            (source / "trust").mkdir()
            path = source / "trust/heldout-initial-rep2.json"
            path.write_text("[]")
            event = {"type": "HarborVerifier", "submitted_files": 0, "judge_calls": 0, "rewards": {"reward": 0}}
            row = SimpleNamespace(status="finished", metrics={"reward": 0}, messages=[event])
            execution = SimpleNamespace(role="initial", repetition=2, rows=[row], evidence=path.name, snapshot_id="initial")
            manifest = {"source": {"name": "jobbench"}}
            audit = {"benchmark": {"name": "jobbench"}}
            arm = {"audit": "heldout", "role": "initial", "repetition": 2, "sha256": digest(path)}
            result = verify_empty_jobbench_arm(source, manifest, audit, arm, [execution])
            self.assertEqual(result["original_reward"], 0)
            event["submitted_files"] = 1
            with self.assertRaisesRegex(ValueError, "empty submission"):
                verify_empty_jobbench_arm(source, manifest, audit, arm, [execution])
            self.assertEqual(path.read_text(), "[]")

    def test_replay_matches_native_requests_before_using_replies(self):
        body = {"model": "deepseek-flash", "messages": [{"role": "user", "content": "Score this memo."}]}
        archived = {"stream": False, "thinking": {"type": "disabled"}, **body}
        requests = {"jobbench-1-0001": (archived, {"id": "original"}),
                    "jobbench-1-0002": (archived, None)}
        replacement = ("jobbench-1-0002", {"id": "retry"})

        def judge(provider, episode, image, submission, logs, has_output):
            self.assertEqual((submission / "memo.txt").read_bytes(), b"memo")
            self.assertTrue(has_output)
            first, second = requests
            self.assertEqual(provider.invoke("chat", body, first), {"id": "original"})
            self.assertEqual(provider.invoke("chat", body, second), {"id": "retry"})
            with self.assertRaisesRegex(ValueError, "changed a rubric request"):
                provider.invoke("chat", body, first)
            return {"reward": 0.5}, 2

        with TemporaryDirectory() as root:
            archive = Path(root) / "submission.tar"
            member = tarfile.TarInfo("memo.txt")
            member.size = 4
            with tarfile.open(archive, "w") as output:
                output.addfile(member, io.BytesIO(b"memo"))
            with patch("trustrsi.integrations.flashrsi.jobbench_audit.judge_submission", side_effect=judge):
                self.assertEqual(_replay_verifier(archive, "image", "jobbench-1", requests, replacement, 16),
                                 ({"reward": 0.5}, 2, 1))

            def changed(provider, *args):
                provider.invoke("chat", {**body, "max_tokens": 12}, replacement[0])

            with patch("trustrsi.integrations.flashrsi.jobbench_audit.judge_submission", side_effect=changed):
                with self.assertRaisesRegex(ValueError, "changed a rubric request"):
                    _replay_verifier(archive, "image", "jobbench-1", requests, replacement, 16)
