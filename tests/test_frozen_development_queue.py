"""Check parallel dispatch without opening any model or task connections."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.pjy_frozen_queue import Runner, already_started, schedule, take_ready
from trustrsi.provider import write_json


def job(name, source):
    return {"job_id": name, "algorithm": "opro", "harness": "codex", "source_benchmark": source}


class FrozenDevelopmentQueueTests(unittest.TestCase):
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
            runner = SimpleNamespace(root=Path(temp), dispatch=dispatch, blocked=lambda: False, admitting=lambda n: n)
            rows = schedule(runner, jobs, 3, 4)
        self.assertEqual({row["job_id"] for row in rows if row["exit_code"] == 0}, {"b", "c", "d"})


if __name__ == "__main__":
    unittest.main()
