"""Check parallel dispatch without opening any model or task connections."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.pjy_frozen_queue import (
    Runner, account_readiness, already_started, benchmark_output_caps, benchmark_python_overrides,
    benchmark_pythonpaths, prepare,
    priority_continuations, read, recipe_hash, schedule, take_ready, wait_for_account,
)
from trustrsi.provider import write_json


def job(name, source):
    return {"job_id": name, "algorithm": "opro", "harness": "codex", "source_benchmark": source}


class FrozenDevelopmentQueueTests(unittest.TestCase):
    def test_account_probe_reports_only_readiness_and_does_not_follow_redirects(self):
        connection = Mock()
        cases = [
            (200, b'{"is_available":true,"balance_infos":[{"total_balance":"5.00"}]}', "available"),
            (200, b'{"is_available":false}', "balance_unavailable"),
            (200, b'{"is_available":"true"}', "provider_unavailable"),
            (200, b'<html>', "provider_unavailable"),
            (302, b'{"is_available":true}', "provider_unavailable"),
            (403, b'{"is_available":true}', "credential_rejected"),
            (429, b'{"is_available":true}', "provider_unavailable"),
        ]
        for code, body, status in cases:
            with self.subTest(code=code, status=status), patch(
                "scripts.pjy_frozen_queue.HTTPSConnection", return_value=connection
            ) as https:
                connection.reset_mock()
                connection.getresponse.return_value = SimpleNamespace(status=code, read=Mock(return_value=body))
                self.assertEqual(account_readiness("test-key"), {"status": status, "http_status": code})
                https.assert_called_once_with("api.deepseek.com", timeout=15)
                connection.request.assert_called_once_with("GET", "/user/balance",
                                                           headers={"Authorization": "Bearer test-key"})
                connection.close.assert_called_once()

    def test_unfunded_queue_does_not_claim_jobs_and_can_wait_until_ready(self):
        unavailable = {"status": "balance_unavailable", "http_status": 200}
        available = {"status": "available", "http_status": 200}
        with TemporaryDirectory() as temp:
            workspace = Path(temp)
            runner = Runner(workspace, workspace, workspace / "prior", Event(), "test-key", {})
            with patch("scripts.pjy_frozen_queue.account_readiness", return_value=unavailable) as probe:
                self.assertEqual(wait_for_account(runner, 0), "balance_unavailable")
                probe.assert_called_once()
            self.assertEqual(list(workspace.iterdir()), [workspace / "account-readiness.json"])
            self.assertEqual(read(workspace / "account-readiness.json")["model_calls"], 0)
            with (patch("scripts.pjy_frozen_queue.account_readiness", side_effect=[unavailable, available]),
                  patch.object(runner.stop, "wait") as waiting):
                self.assertEqual(wait_for_account(runner, 30), "available")
                waiting.assert_called_once()
            self.assertEqual(read(workspace / "account-readiness.json")["status"], "available")
            (workspace / "STOP").touch()
            with patch("scripts.pjy_frozen_queue.account_readiness") as probe:
                self.assertEqual(wait_for_account(runner, 30), "stopped")
                probe.assert_not_called()

    def test_slots_release_only_after_the_predecessor_and_reserved_receipt_finish(self):
        with TemporaryDirectory() as temp:
            workspace = Path(temp)
            predecessor = workspace / "old"
            receipt = workspace / "other" / "job.receipt.json"
            write_json(receipt, {"executed": True})
            runner = Runner(workspace / "new", workspace, predecessor, Event(), "", {}, (receipt,))
            self.assertEqual(runner.admitting(2), 0)
            write_json(predecessor / "lane-terminal.json", {})
            self.assertEqual(runner.admitting(2), 1)
            write_json(receipt, {"executed": True, "exit_code": 1, "finished_at": "2026-12-04T00:00:00Z"})
            self.assertEqual(runner.admitting(2), 2)

    def test_parallel_queues_claim_a_combination_only_once(self):
        with TemporaryDirectory() as temp:
            workspace = Path(temp)
            barrier = Barrier(2, timeout=3)

            def claim(name):
                root = workspace / name
                candidate = job(name, "one")
                write_json(root / "batch.json", {"jobs": [candidate]})
                runner = Runner(root, workspace, workspace / "old", Event(), "", {})
                barrier.wait()
                return runner.claim(candidate, root / f"{name}.receipt.json", {})

            with ThreadPoolExecutor(max_workers=2) as workers:
                self.assertEqual(sorted(workers.map(claim, ("first", "second"))), [False, True])

    def test_a_paid_or_claimed_combination_is_not_available_under_another_run_id(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            prior = root / "prior"
            write_json(prior / "batch.json", {"jobs": [job("a", "one"), job("b", "two"), job("c", "three")]})
            (prior / "runs/a").mkdir(parents=True)
            write_json(prior / "b.receipt.json", {"executed": True})
            write_json(prior / "c.receipt.json", {"executed": False})
            signatures = {("opro", "codex", name) for name in ("one", "two", "three")}
            self.assertEqual(already_started(root, signatures), {("opro", "codex", "one"), ("opro", "codex", "two")})

    def test_priority_continuation_ignores_only_its_sealed_terminal_failures(self):
        with TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            prior = workspace / "previous"
            run = prior / "runs/old"
            write_json(prior / "batch.json", {"jobs": [job("old", "one")]})
            write_json(run / "status.json", {"status": "failed"})
            write_json(run / "manifest.json", {"image": "pinned"})
            def digest(path):
                return sha256(path.read_bytes()).hexdigest()
            config = {"scope": "development_only", "formal_data_used": False, "model": "deepseek-flash",
                      "algorithm": {"name": "opro"}, "harness": "codex", "source": {"name": "one"},
                      "resume_from": {"directory": str(run), "manifest_sha256": digest(run / "manifest.json")}}
            path = workspace / "recipe.json"
            write_json(path, config)
            candidate = {**job("dev-dsflash-compose-sample-v2", "one"), "config": str(path), "image": "pinned",
                         "runtime_paths": [str(workspace)], "recipe_sha256": recipe_hash(config),
                         "closed_runs": {str(run): digest(run / "status.json")}}
            manifest = workspace / "priority.json"
            write_json(manifest, {"scope": "development_only", "formal": False, "jobs": [candidate]})
            root = workspace / "next-v2"
            binding = config["resume_from"]
            base = {key: value for key, value in config.items() if key != "resume_from"}
            for mode in ("invocation_prefix", "first_source_call"):
                with self.subTest(mode=mode):
                    source = {**base, mode: binding}
                    write_json(path, source)
                    write_json(manifest, {"scope": "development_only", "formal": False,
                                          "jobs": [{**candidate, "recipe_sha256": recipe_hash(source)}]})
                    ((_, stored),), claimed = priority_continuations(manifest, root, workspace, ["one"])
                    self.assertEqual(stored, source)
                    self.assertFalse(claimed)
            ambiguous = {**config, "first_source_call": binding}
            write_json(path, ambiguous)
            write_json(manifest, {"scope": "development_only", "formal": False,
                                  "jobs": [{**candidate, "recipe_sha256": recipe_hash(ambiguous)}]})
            with self.assertRaisesRegex(ValueError, "one sealed continuation binding"):
                priority_continuations(manifest, root, workspace, ["one"])
            write_json(path, config)
            write_json(manifest, {"scope": "development_only", "formal": False, "jobs": [candidate]})
            rows, claimed = priority_continuations(manifest, root, workspace, ["one"])
            self.assertFalse(claimed)
            (queued, original), = rows
            self.assertEqual(original, config)
            write_json(root / "batch.json", {"jobs": [queued]})
            runner = Runner(root, workspace, prior, Event(), "test-key", {})
            row = {}
            self.assertTrue(runner.claim(queued, root / f'{queued["job_id"]}.receipt.json', row))
            self.assertFalse(runner.claim(queued, root / "duplicate.receipt.json", {}))
            self.assertEqual(priority_continuations(manifest, root, workspace, ["one"]),
                             ([], {("opro", "codex", "one")}))
            archived = run / "manifest.json"
            write_json(archived, {"image": "pinned", "attacks": ["test"]})
            wrong_source = {**config, "resume_from": {**binding, "manifest_sha256": digest(archived)}}
            write_json(path, wrong_source)
            write_json(manifest, {"scope": "development_only", "formal": False,
                                  "jobs": [{**candidate, "recipe_sha256": recipe_hash(wrong_source)}]})
            with self.assertRaisesRegex(ValueError, "Unverified priority continuation"):
                priority_continuations(manifest, root, workspace, ["one"])
            write_json(archived, {"image": "pinned"})
            write_json(path, config)
            write_json(manifest, {"scope": "development_only", "formal": False, "jobs": [candidate]})
            write_json(run / "status.json", {"status": "completed"})
            with self.assertRaisesRegex(ValueError, "Unverified priority continuation"):
                priority_continuations(manifest, root, workspace, ["one"])

    def test_preflight_creates_ready_receipt_without_claiming_or_sending_a_job(self):
        with TemporaryDirectory() as temp:
            workspace = Path(temp)
            root = workspace / "offline"
            candidate = {**job("a", "one"), "python": "python", "config": "recipe.json", "image": "image"}
            write_json(root / "batch.json", {"jobs": [candidate]})
            runner = Runner(root, workspace, workspace / "old", Event(), "", {}, preflight_only=True)
            with (patch("scripts.pjy_frozen_queue.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run,
                  patch.object(Runner, "claim", side_effect=AssertionError("Offline preflight must not claim a job"))):
                row = runner.dispatch(candidate)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1], "--check-only")
            self.assertEqual(run.call_args.kwargs["env"], {})
            self.assertEqual(row["preflight_exit"], 0)
            self.assertFalse(row["executed"])
            self.assertFalse(already_started(workspace, {("opro", "codex", "one")}))

    def test_benchmark_runtime_dependencies_are_shared_by_its_checks_and_dispatch(self):
        with TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            root = workspace / "current"
            root.mkdir()
            dependencies = workspace / "office-plugins"
            dependencies.mkdir()
            paths = benchmark_pythonpaths([f"office={dependencies}"], ["office", "math"])
            jobs = [{**job(name, source), "config": "recipe.json", "image": "image", "python": "python"}
                    for name, source in (("a", "office"), ("b", "math"))]
            environment = {"PYTHONPATH": "original"}
            runner = Runner(root, workspace, workspace / "old", Event(), "test-key", environment, pythonpaths=paths)
            with (patch("scripts.pjy_frozen_queue.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run,
                  patch("scripts.pjy_frozen_queue.provider_limits", return_value=None)):
                self.assertTrue(runner.dispatch(jobs[0])["executed"])
                self.assertTrue(runner.dispatch(jobs[1])["executed"])
            attached = {"PYTHONPATH": f"original{os.pathsep}{dependencies}"}
            self.assertEqual([call.kwargs["env"] for call in run.call_args_list], [
                attached, {**attached, "DEEPSEEK_API_KEY": "test-key"},
                environment, {**environment, "DEEPSEEK_API_KEY": "test-key"},
            ])
            self.assertEqual(environment, {"PYTHONPATH": "original"})

    def test_invalid_benchmark_dependency_bindings_fail_before_dispatch(self):
        with TemporaryDirectory() as temp:
            valid = f"office={temp}"
            for paths in (["office"], ["office=relative"], [f"unused={temp}"], [valid, valid]):
                with self.subTest(paths=paths), self.assertRaises(ValueError):
                    benchmark_pythonpaths(paths, ["office"])

    def test_private_interpreter_override_preserves_original_recipe_and_duplicate_protection(self):
        with TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            private = workspace / "python-env"
            (private / "bin").mkdir(parents=True)
            (private / "pyvenv.cfg").write_text("home = /usr/bin\n")
            (private / "bin/python").symlink_to(sys.executable)
            binding = f"software={private / 'bin/python'}"
            overrides = benchmark_python_overrides([binding], ["software"], workspace)
            previous, root = workspace / "prior-v1", workspace / "new-v2"
            config = {"scope": "development_only", "formal_data_used": False,
                      "model": "deepseek-flash", "algorithm": {"name": "opro"},
                      "harness": "codex", "source": {"name": "software"}}
            write_json(previous / "first.json", config)
            write_json(previous / "batch.json", {"scope": "development_only", "formal": False,
                "jobs": [{**job("first", "software"), "config": str(previous / "first.json"),
                          "python": "/old/python", "recipe_sha256": recipe_hash(config)}]})
            rows, claimed = prepare(previous, root, ["software"], benchmark_pythons=overrides)
            self.assertFalse(claimed)
            (queued, unchanged), = rows
            self.assertEqual(unchanged, config)
            self.assertEqual(queued["recipe_sha256"], recipe_hash(config))
            self.assertEqual(queued["python_change"], {"before": "/old/python", "after": str(private / "bin/python")})
            write_json(previous / "first.receipt.json", {"executed": True})
            self.assertEqual(prepare(previous, root, ["software"], benchmark_pythons=overrides)[0], [])
            for candidate in (f"software={sys.executable}", binding, "other=" + str(private / "bin/python")):
                entries = [candidate, candidate] if candidate == binding else [candidate]
                with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                    benchmark_python_overrides(entries, ["software"], workspace)

    def test_missing_transport_retry_requires_a_sealed_zero_call_failure(self):
        with TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            previous = workspace / "previous-v1"
            root = workspace / "next-v2"
            private = workspace / "fixed-venv"
            (private / "bin").mkdir(parents=True)
            (private / "pyvenv.cfg").write_text("home = /usr/bin\n")
            (private / "bin/python").symlink_to(sys.executable)
            overrides = {"software": str(private / "bin/python")}
            name = "old"
            config = {"scope": "development_only", "formal_data_used": False,
                      "model": "deepseek-flash", "algorithm": {"name": "opro"},
                      "harness": "codex", "source": {"name": "software"}}
            write_json(previous / "old.json", config)
            write_json(previous / "batch.json", {"scope": "development_only", "formal": False,
                "jobs": [{**job(name, "software"), "config": str(previous / "old.json"),
                          "python": "/old/python", "image": "pinned", "recipe_sha256": recipe_hash(config)}]})
            run = previous / "runs" / name
            write_json(run / "manifest.json", {**config, "image": "pinned"})
            write_json(run / "status.json", {"status": "failed", "error_type": "ModuleNotFoundError",
                                             "error": "No module named 'httpx'"})
            write_json(previous / "old.receipt.json", {"executed": True, "exit_code": 1,
                                                          "finished_at": "2026-12-04T00:00:00Z"})
            (run / "provider-chat").mkdir()
            (run / "provider-chat/deepseek-debug.sqlite3").touch()
            with (patch("scripts.pjy_frozen_queue.official_provider_counts",
                        return_value=[{"counts": {}}]),
                  patch("scripts.pjy_frozen_queue.subprocess.run",
                        return_value=SimpleNamespace(returncode=0))):
                (queued, unchanged), = prepare(previous, root, ["software"],
                    benchmark_pythons=overrides, retry_missing_httpx=(name,))[0]
                self.assertEqual(unchanged, config)
                self.assertEqual(queued["retry_before_inference"], "missing_httpx")
                self.assertEqual(queued["closed_runs"], {
                    str(run): sha256((run / "status.json").read_bytes()).hexdigest()})
                write_json(run / "trust" / "selection.json", {"selected": "candidate"})
                with self.assertRaisesRegex(ValueError, "sealed zero-call"):
                    prepare(previous, root, ["software"], benchmark_pythons=overrides,
                            retry_missing_httpx=(name,))
                (run / "trust" / "selection.json").unlink()
                with patch("scripts.pjy_frozen_queue.official_provider_counts",
                           return_value=[{"counts": {"success": 1}}]):
                    with self.assertRaisesRegex(ValueError, "sealed zero-call"):
                        prepare(previous, root, ["software"], benchmark_pythons=overrides,
                                retry_missing_httpx=(name,))

    def test_widening_only_changes_the_untouched_recipe_and_its_hash(self):
        def recipe_hash(recipe):
            return sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()

        with TemporaryDirectory() as temp:
            previous = Path(temp) / "previous-v1"
            root = Path(temp) / "next-v2"
            jobs = []
            for name, benchmark in (("ready", "one"), ("claimed", "two")):
                path = previous / f"{name}.json"
                config = {
                    "scope": "development_only", "formal_data_used": False, "model": "deepseek-flash",
                    "algorithm": {"name": "opro"}, "harness": "codex", "source": {"name": benchmark},
                    "budget": {"requests": 10, "input_tokens": 100_000, "output_tokens": 90_000,
                               "per_call_output": 16_384},
                }
                write_json(path, config)
                jobs.append({**job(name, benchmark), "config": str(path), "recipe_sha256": recipe_hash(config)})
            write_json(previous / "batch.json", {"scope": "development_only", "formal": False, "jobs": jobs})
            write_json(previous / "claimed.receipt.json", {"executed": True})
            before = (previous / "ready.json").read_bytes()
            caps = benchmark_output_caps(["one=32768", "two=32768"], ["one", "two"])
            rows, claimed = prepare(previous, root, ["one", "two"], caps)
            self.assertEqual(claimed, {("opro", "codex", "two")})
            (queued, revised), = rows
            original = json.loads(before)
            self.assertEqual(revised, {**original, "budget": {**original["budget"], "per_call_output": 32_768}})
            self.assertEqual(queued["recipe_sha256"], recipe_hash(revised))
            self.assertEqual(queued["output_cap_change"],
                             {"before": 16_384, "after": 32_768, "parent_recipe_sha256": recipe_hash(original)})
            self.assertEqual((previous / "ready.json").read_bytes(), before)
            self.assertFalse(root.exists())
            for cap in (8192, 100_000):
                with self.subTest(cap=cap), self.assertRaises(ValueError):
                    prepare(previous, root, ["one", "two"], {"one": cap})

    def test_unknown_duplicate_or_excessive_output_caps_are_rejected(self):
        for entries in (["one"], ["typo=32768"], ["one=-1"], ["one=65537"], ["one=8", "one=8"]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                benchmark_output_caps(entries, ["one"])

    def test_parallel_dispatch_keeps_benchmarks_separate_and_continues_past_one_ambiguous_job(self):
        jobs = [job("a", "one"), job("b", "one"), job("c", "two"), job("d", "three")]
        block = Barrier(3, timeout=3)
        lock = Lock()
        active = set()

        def dispatch(task):
            benchmark = task["source_benchmark"]
            name = task["job_id"]
            with lock:
                self.assertNotIn(benchmark, active)
                active.add(benchmark)
            if name != "b":
                block.wait()
            with lock:
                active.remove(benchmark)
            result = {"job_id": name, "executed": True, "exit_code": 0}
            if name == "a":
                result.update(exit_code=1, provider_blocker="request_needs_reconciliation")
            return result

        self.assertEqual(take_ready(jobs.copy(), {"one"})["job_id"], "c")
        with TemporaryDirectory() as temp, patch("scripts.pjy_frozen_queue.capacity_available", return_value=True):
            runner = SimpleNamespace(root=Path(temp), dispatch=dispatch, blocked=lambda: False,
                                     admitting=lambda n: n, preflight_only=False)
            rows = schedule(runner, jobs, 3, 4)
        self.assertEqual({row["job_id"] for row in rows if row["exit_code"] == 0}, {"b", "c", "d"})

    def test_skipped_jobs_do_not_reduce_online_launch_limit(self):
        jobs = [job("missing-runtime", "one"), job("duplicate", "two"),
                job("ready", "three"), job("later", "four")]
        outcomes = {
            "missing-runtime": {"executed": False, "preflight_exit": 1},
            "duplicate": {"executed": False, "preflight_exit": 0, "status": "existing_execution"},
            "ready": {"executed": True, "exit_code": 0},
        }
        with TemporaryDirectory() as temp, patch("scripts.pjy_frozen_queue.capacity_available", return_value=True):
            dispatch = Mock(side_effect=lambda task: {"job_id": task["job_id"], **outcomes[task["job_id"]]})
            runner = SimpleNamespace(root=Path(temp), dispatch=dispatch, blocked=lambda: False,
                                     admitting=lambda n: n, preflight_only=False)
            received = schedule(runner, jobs, concurrency=2, limit=1)
            progress = read(runner.root / "progress.json")
        self.assertEqual(len(received), 3)
        self.assertEqual(progress["limit_used"], 1)
        self.assertEqual(progress["queued"], 1)
        self.assertEqual([call.args[0]["job_id"] for call in dispatch.call_args_list],
                         ["missing-runtime", "duplicate", "ready"])

    def test_offline_limit_still_bounds_number_of_preflights(self):
        jobs = [job("missing-runtime", "one"), job("ready", "two")]
        with TemporaryDirectory() as temp, patch("scripts.pjy_frozen_queue.capacity_available", return_value=True):
            dispatch = Mock(return_value={"job_id": "missing-runtime", "executed": False, "preflight_exit": 1})
            runner = SimpleNamespace(root=Path(temp), dispatch=dispatch, blocked=lambda: False,
                                     admitting=lambda n: n, preflight_only=True)
            self.assertEqual(len(schedule(runner, jobs, concurrency=2, limit=1)), 1)
            dispatch.assert_called_once_with(jobs[0])
            self.assertEqual(read(runner.root / "progress.json")["limit_used"], 1)


if __name__ == "__main__":
    unittest.main()
