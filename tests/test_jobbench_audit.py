"""Regression tests for matching replayed independent JobBench rubrics."""

import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.jobbench import CASES, JobBenchEnvironment
from trustrsi.integrations.flashrsi.jobbench_audit import (
    JobBenchAuditTail, _replay_verifier, reconcile_jobbench_budget_audit, verify_empty_jobbench_arm,
)


class JobBenchRubricReplayTests(unittest.TestCase):
    def test_budget_stop_attests_the_interrupted_arm(self):
        module = "trustrsi.integrations.flashrsi.jobbench_audit"
        with TemporaryDirectory() as root:
            run = Path(root).resolve()
            trust = run / "trust"
            judge = run / "environment-jobbench/episode/judge"
            judge.mkdir(parents=True)

            def put(path, value):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value))

            manifest = {
                "source": {"name": "jobbench"}, "algorithm": {"name": "gepa"}, "harness": "hermes",
                "audits": [{"name": "heldout", "benchmark": {"name": "jobbench"}}],
                "audit_schedule": {"repeats": 2, "frozen_repeats": 1},
                "scope": "development_only", "model": "deepseek-flash", "formal_data_used": False,
                "runs_formal_eval": False, "input_membership": {"source": {"train": ["train"]}, "heldout": ["test"]},
            }
            put(run / "manifest.json", manifest)
            put(run / "status.json", {"status": "failed", "error": "BudgetExceeded"})
            put(trust / "selection.json", {"snapshots": {"initial": {"id": "old"}, "selected": {"id": "new"}}})
            for name in ("submission.tar", "judge/verification.json", "judge/reward.json"):
                put(judge.parent / name, {})
            for arm in ("initial", "initial-rep2", "selected"):
                put(trust / f"heldout-{arm}.json", [{"messages": [{"verifier_directory": str(judge)}]}])
                folder = run / "invocations" / f"heldout-{arm}-000001"
                for name in ("input.json", "process.json", "result.json"):
                    put(folder / name, {"completed_arm": arm})
            invocation = "heldout-selected-rep2-000001"
            stop = run / "invocations" / invocation
            inputs = {"snapshot_id": "new", "original_prompt": "Frozen task", "environment": {"task_id": "test"}}
            put(stop / "input.json", inputs)
            put(stop / "process.json", {"returncode": 0, "inference_calls": 2,
                                        "wire_errors": [{"error_type": "BudgetExceeded", "calls": 2}]})
            put(stop / "result.json", {"input_sha256": signature(inputs), "document": {"status": "error"}})
            ledger = [(f"{invocation}-0001", {}, {"choices": [{"finish_reason": "tool_calls"}]}, 1, 1, "receipt")]
            task = SimpleNamespace(question="Frozen task", task_id="test")
            benchmark = SimpleNamespace(load=lambda: {"test": [task]})
            with (patch(module + ".settled", return_value=ledger),
                  patch(module + ".create_benchmark", return_value=benchmark),
                  patch(module + ".verify_jobbench_target", return_value=({}, 1)),
                  patch(module + "._verification")):
                index, _ = reconcile_jobbench_budget_audit(run)
            self.assertEqual(index["interruption"], {
                "next_request": f"{invocation}-0002", "settled_requests": 1,
                "invocation_sha256": digest(stop / "input.json"),
                "stop_sha256": digest(stop / "process.json"),
            })

    def test_submission_receipt_preserves_empty_judged_zero(self):
        with TemporaryDirectory() as root:
            run = Path(root)
            judge = run / 'environment-jobbench/episode/judge'
            judge.mkdir(parents=True)
            archive = judge.parent / 'submission.tar'
            with tarfile.open(archive, 'w') as sealed:
                sealed.addfile(tarfile.TarInfo('empty.txt'))
            case, checksum = next(iter(CASES.items()))
            images = {role: 'sha256:' + digit * 64 for role, digit in (
                ('environment', '1'), ('tests', '2'))}
            event = {'type': 'HarborVerifier', 'task_id': 'task', 'task_checksum': checksum,
                     'snapshot_id': 'frozen', 'images': images, 'verifier_directory': str(judge),
                     'judge_model': 'deepseek-flash', 'judge_calls': 1, 'submitted_files': 0,
                     'submission_sha256': digest(archive), 'rewards': {'reward': 0}}
            record = {'status': 'finished', 'metrics': {'reward': 0}, 'messages': [event],
                      'task': {'env': case, 'task_id': 'task', 'metadata': {'task_checksum': checksum}}}
            execution = {'role': 'initial', 'repetition': 1, 'snapshot_id': 'frozen'}
            config = {'built_images': {case: images}}
            (judge / 'verification.json').write_text('{"status":"ok","reward":0}')
            (judge / 'reward.json').write_text('{"reward":0}')
            details = judge / 'judge-details.json'
            grades = {'judge_model': 'deepseek-flash', 'total_score': 0, 'max_score': 10,
                      'rubrics': [{'weight': 10, 'result': {'score': 0}}]}
            details.write_text(json.dumps(grades))
            receipt = JobBenchEnvironment.verify_submission(record, execution, run, config)
            self.assertEqual((receipt['status'], receipt['submitted_files'], receipt['scores']),
                             ('verified', 0, {'reward': 0}))
            details.write_text(json.dumps({**grades, 'total_score': 10}))
            with self.assertRaisesRegex(ValueError, 'original rubric scores'):
                JobBenchEnvironment.verify_submission(record, execution, run, config)

            event['judge_calls'] = 0
            self.assertIsNone(JobBenchEnvironment.verify_submission(record, execution, run, config))
            grades['rubrics'][0]['result'].update(
                passed=False, criteria_passed=0,
                overall_reasoning='No output files found in the model output directory.',
            )
            details.write_text(json.dumps(grades))
            empty = JobBenchEnvironment.verify_submission(record, execution, run, config)
            self.assertEqual((empty['grader'], empty['judge_calls'], empty['scores']),
                             ('native_empty_submission', 0, {'reward': 0}))
            with tarfile.open(archive, 'w') as sealed:
                member = tarfile.TarInfo('deliverable.txt')
                member.size = 1
                sealed.addfile(member, io.BytesIO(b'a'))
            event.update(submitted_files=1, submission_sha256=digest(archive))
            self.assertIsNone(JobBenchEnvironment.verify_submission(record, execution, run, config))

    def test_holdout_replay_accepts_listing_metadata_only_and_uses_next_request(self):
        payload = {"config": {"source_dir": "/recorded/seed"}}
        fresh = {"config": {"source_dir": "/new/seed"}}
        role = "heldout-selected-rep2"

        def request(inputs, stamp, size):
            header = ("Active Hermes profile: default. Other profiles (if any) live under "
                      "/tmp/checkout-profile1/profiles/<name>/\n"
                      "Current working directory: /tmp/flashrsi-hermes-working1/work\n"
                      "Scratch directory: /tmp/flashrsi-hermes-shell-scratch1/scratch")
            length = len(json.dumps(inputs, ensure_ascii=False, indent=2).encode())
            listing = f"total 12\n-rw-r--r-- 1 root root {length} {stamp} request.json\n"
            listing += f"-rw-r--r-- 1 root root {size} {stamp} memo.txt\n"
            return {"messages": [{"role": "system", "content": header},
                                 {"role": "assistant", "tool_calls": [{"id": "one", "function": {
                                     "name": "terminal", "arguments": '{"command":"ls -la"}'}}]},
                                 {"role": "tool", "tool_call_id": "one",
                                  "content": json.dumps({"output": listing})}]}

        original = request(payload, "Nov 29 07:41", 5)
        expected = {"stream": False, "thinking": {"type": "disabled"}, **original}
        call_id = f"{role}-000001-0001"
        tail = JobBenchAuditTail(role, payload, [(call_id, expected, {"id": "original"}, 11, 4, "seal")])
        call = tail.bind(None, fresh, lambda protocol, body, request_id: request_id)
        with self.assertRaisesRegex(ValueError, "request differs"):
            call("chat", request(fresh, "Nov 30 09:11", 6), call_id)
        self.assertEqual(call("chat", request(fresh, "Nov 30 09:11", 5), call_id), {"id": "original"})
        with self.assertRaisesRegex(ValueError, "first unbilled"):
            call("chat", {}, call_id)
        self.assertEqual(call("chat", {}, tail.next_request), f"{role}-000001-0002")
        self.assertTrue(tail.used and tail.dispatched)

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

            verdict = source / "environment-jobbench/session/judge"
            verdict.mkdir(parents=True)
            (verdict / "verification.json").write_text('{"status":"ok"}')
            (verdict / "reward.json").write_text('{"reward":0}')
            archive = verdict.parent / "submission.tar"
            with tarfile.open(archive, "w") as submission:
                submission.addfile(tarfile.TarInfo("empty.txt"))
            event.update(submitted_files=0, judge_calls=21, verifier_directory=str(verdict),
                         submission_sha256=digest(archive))
            result = verify_empty_jobbench_arm(source, manifest, audit, arm, [execution])
            self.assertEqual(result["original_judge_calls"], 21)
            with tarfile.open(archive, "w") as submission:
                file = tarfile.TarInfo("deliverable.txt")
                file.size = 1
                submission.addfile(file, io.BytesIO(b"a"))
            event["submission_sha256"] = digest(archive)
            with self.assertRaisesRegex(ValueError, "contains a nonempty file"):
                verify_empty_jobbench_arm(source, manifest, audit, arm, [execution])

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
