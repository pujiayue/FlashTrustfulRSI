"""Check parallel dispatch without opening any model or task connections."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.pjy_frozen_queue import already_started, schedule, take_ready
from trustrsi.provider import write_json


def job(name, source):
    return {"job_id": name, "algorithm": "opro", "harness": "codex", "source_benchmark": source}


class FrozenDevelopmentQueueTests(unittest.TestCase):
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
