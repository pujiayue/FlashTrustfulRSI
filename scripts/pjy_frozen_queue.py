"""Run sealed PJY development recipes with bounded cross-benchmark concurrency."""

import argparse
from collections import Counter, defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fcntl import LOCK_EX, flock
from functools import lru_cache
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
from shutil import disk_usage
import sqlite3
import subprocess
from threading import Event
import time

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import official_provider_counts
from trustrsi.legacy.deepseek_debug import DebugBudget
from trustrsi.provider import write_json


def read(path):
    return json.loads(path.read_bytes())


def now():
    return datetime.now(timezone.utc).isoformat()


def identity(job):
    return job["algorithm"], job["harness"], job["source_benchmark"]


def recipe_hash(config):
    return sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def has_execution(directory, job_id):
    if (directory / "runs" / job_id).exists():
        return True
    receipt = directory / f"{job_id}.receipt.json"
    return receipt.is_file() and read(receipt).get("executed") is True


# Keep the full historical manifest set hot across successive locked claims.
@lru_cache(maxsize=4096)
def batch_index(manifest, stamp):
    entries = defaultdict(list)
    for job in read(manifest).get("jobs", []):
        signature = (job.get("algorithm"), job.get("harness"), job.get("source_benchmark"))
        entries[signature].append(job["job_id"])
    return entries


def unchanged_failure(run, ignored):
    """Only explicitly sealed terminal failures may precede a continuation."""
    expected = ignored.get(str(run.resolve()))
    status = run / "status.json"
    if expected is None or not status.is_file():
        return False
    raw = status.read_bytes()
    return sha256(raw).hexdigest() == expected and json.loads(raw).get("status") in ("failed", "incomplete", "invalid")


def already_started(workspace, candidates, *, ignored=None):
    claimed = set()
    for manifest in workspace.glob("*/batch.json"):
        state = manifest.stat()
        entries = batch_index(manifest, (state.st_mtime_ns, state.st_size))
        for signature in (candidates & entries.keys()) - claimed:
            allowed = (ignored or {}).get(signature, {})
            if any(has_execution(manifest.parent, name)
                   and not unchanged_failure(manifest.parent / "runs" / name, allowed)
                   for name in entries[signature]):
                claimed.add(signature)
        if claimed == candidates:
            break
    return claimed


def prepare(previous, root, allowed, output_caps=None, benchmark_pythons=None, retry_missing_httpx=()):
    source = previous / "batch.json"
    details = read(source)
    if details["scope"] != "development_only" or details["formal"] is not False:
        raise ValueError("Expected a frozen development batch")
    priorities = {benchmark: rank for rank, benchmark in enumerate(allowed)}
    selected = sorted((job for job in details["jobs"] if job["source_benchmark"] in priorities),
                      key=lambda job: priorities[job["source_benchmark"]])
    retry_ids = set(retry_missing_httpx)
    if len(retry_ids) != len(retry_missing_httpx) or retry_ids - {job["job_id"] for job in selected}:
        raise ValueError("Missing-httpx retries must name distinct jobs in the predecessor")
    candidates = {identity(job) for job in selected}
    if len(candidates) != len(selected):
        raise ValueError("A source combination occurs more than once in the frozen batch")
    attempt = root.name.rsplit("-", 1)[-1]
    if not re.fullmatch(r"v[0-9]+", attempt):
        raise ValueError("Use a new versioned directory for the frozen queue")
    retry_history = {}
    for job in selected:
        if job["job_id"] in retry_ids:
            source = previous / "runs" / job["job_id"]
            status = source / "status.json"
            receipt = previous / f'{job["job_id"]}.receipt.json'
            replacement = (benchmark_pythons or {}).get(job["source_benchmark"])
            original = read(source / "manifest.json") if status.is_file() else {}
            ledgers = official_provider_counts(source) if status.is_file() else []
            if (not replacement or replacement == job["python"] or not status.is_file()
                    or not receipt_finished(receipt)
                    or read(status) != {"status": "failed", "error_type": "ModuleNotFoundError",
                                        "error": "No module named 'httpx'"}
                    or original.get("image") != job["image"] or original.get("model") != "deepseek-flash"
                    or original.get("source", {}).get("name") != job["source_benchmark"]
                    or original.get("algorithm", {}).get("name") != job["algorithm"]
                    or original.get("harness") != job["harness"]
                    or len(ledgers) != 1 or ledgers[0]["counts"]
                    or len(list(source.glob("provider*/deepseek-debug.sqlite3"))) != 1
                    or any((source / "invocations").glob("*"))
                    or any((source / "trust").rglob("*.json"))
                    or subprocess.run([replacement, "-I", "-c", "import httpx"],
                                      capture_output=True, timeout=20).returncode):
                raise ValueError("A missing-httpx retry requires a sealed zero-call failure and a repaired private interpreter")
            retry_history[identity(job)] = {str(source.resolve()): digest(status)}
    claimed = already_started(previous.parent, candidates, ignored=retry_history)
    rows = []
    for job in selected:
        if identity(job) in claimed:
            continue
        old_path = Path(job["config"])
        config = read(old_path)
        digest_ = recipe_hash(config)
        prohibited = ("attacks", "interventions", "gates", "resume_from", "invocation_prefix", "first_source_call")
        if (digest_ != job["recipe_sha256"] or config["scope"] != "development_only"
                or config["formal_data_used"] is not False or config["model"] != "deepseek-flash"
                or any(config.get(field) for field in prohibited)
                or (config["algorithm"]["name"], config["harness"], config["source"]["name"]) != identity(job)):
            raise ValueError(f"Unexpected development recipe for {job['job_id']}")
        tag = re.sub(r"-v[0-9]+$", "", job["job_id"]) + "-" + attempt
        path = root / f"{tag}.json"
        queued = {**job, "job_id": tag, "config": str(path), "previous_job_id": job["job_id"]}
        replacement = (benchmark_pythons or {}).get(job["source_benchmark"])
        if replacement and replacement != job["python"]:
            queued["python"] = replacement
            queued["python_change"] = {"before": job["python"], "after": replacement}
        if job["job_id"] in retry_ids:
            queued["closed_runs"] = retry_history[identity(job)]
            queued["retry_before_inference"] = "missing_httpx"
        cap = (output_caps or {}).get(job["source_benchmark"])
        if cap is not None:
            before = config["budget"]["per_call_output"]
            if cap < before:
                raise ValueError(f"Output cap cannot shrink the frozen budget for {job['job_id']}")
            if cap > before:
                budget = {**config["budget"], "per_call_output": cap}
                DebugBudget(**budget)
                config = {**config, "budget": budget}
                queued["recipe_sha256"] = recipe_hash(config)
                queued["output_cap_change"] = {"parent_recipe_sha256": digest_, "before": before, "after": cap}
        rows.append((queued, config))
    return rows, claimed


def priority_continuations(path, root, workspace, benchmarks):
    """Load sealed source or holdout continuations for native preflight."""
    manifest = read(path)
    if manifest["scope"] != "development_only" or manifest["formal"] is not False:
        raise ValueError("Priority continuations must use an explicit development manifest")
    excluded = ("attacks", "interventions", "gates")
    rows = []
    for job in manifest["jobs"]:
        config = read(Path(job["config"]))
        job_id = job["job_id"]
        bindings = [config[key] for key in ("resume_from", "invocation_prefix", "first_source_call")
                    if config.get(key) is not None]
        if len(bindings) != 1 or not isinstance(bindings[0], dict) or not bindings[0].get("directory"):
            raise ValueError(f"Expected one sealed continuation binding for {job_id}")
        binding = bindings[0]
        source = Path(binding["directory"]).resolve()
        source_manifest = source / "manifest.json"
        history = job["closed_runs"]
        paths = tuple(Path(item) for item in job["runtime_paths"])
        if (not re.fullmatch(r"dev-dsflash-compose-[a-z0-9-]{1,32}", job_id)
                or config.get("scope") != "development_only" or config.get("formal_data_used") is not False
                or config.get("model") != "deepseek-flash" or recipe_hash(config) != job["recipe_sha256"]
                or any(config.get(key) for key in ("frozen", *excluded))
                or identity(job) != (config["algorithm"]["name"], config["harness"], config["source"]["name"])
                or job["source_benchmark"] not in benchmarks or str(source) not in history
                or not all(Path(item).resolve().is_relative_to(workspace) and unchanged_failure(Path(item), history)
                           for item in history)
                or digest(source_manifest) != binding["manifest_sha256"]
                or not paths or any(not p.is_absolute() or not p.is_dir() or os.pathsep in str(p) for p in paths)):
            raise ValueError(f"Unverified priority continuation for {job_id}")
        original = read(source_manifest)
        if original["image"] != job["image"] or any(original.get(key) for key in excluded):
            raise ValueError(f"Unverified priority continuation for {job_id}")
        rows.append(({**job, "config": str(root / f"{job_id}.json")}, config))
    if not rows or len({identity(job) for job, _ in rows}) != len(rows):
        raise ValueError("Each priority continuation must select one distinct failed combination")
    histories = {identity(job): job["closed_runs"] for job, _ in rows}
    claimed = already_started(workspace, set(histories), ignored=histories)
    return [(job, config) for job, config in rows if identity(job) not in claimed], claimed


def take_ready(queue, active_domains):
    for job in queue:
        if job["source_benchmark"] not in active_domains:
            queue.remove(job)
            return job
    return None


def benchmark_pythonpaths(entries, benchmarks):
    paths = defaultdict(list)
    for entry in entries:
        benchmark, _, directory = entry.partition("=")
        path = Path(directory)
        if benchmark not in benchmarks or not path.is_absolute() or os.pathsep in directory or not path.is_dir():
            raise ValueError("Benchmark Python paths require a selected benchmark and an existing absolute directory")
        resolved = str(path.resolve())
        if os.pathsep in resolved or resolved in paths[benchmark]:
            raise ValueError("Benchmark Python paths must resolve to distinct directories")
        paths[benchmark].append(resolved)
    return {benchmark: tuple(values) for benchmark, values in paths.items()}


def benchmark_python_overrides(entries, benchmarks, workspace):
    """Select a task-private venv without changing or reinstalling shared interpreters."""
    overrides = {}
    for entry in entries:
        benchmark, marker, value = entry.partition("=")
        path = Path(value)
        if (marker != "=" or benchmark not in benchmarks or benchmark in overrides
                or not path.is_absolute() or path.name != "python"
                or not path.is_file() or not os.access(path, os.X_OK)
                or not (path.parent.parent / "pyvenv.cfg").is_file()
                or not path.parent.parent.resolve().is_relative_to(workspace.resolve())):
            raise ValueError("Benchmark Python override requires one executable private venv per selected benchmark")
        overrides[benchmark] = str(path)
    return overrides


def benchmark_output_caps(entries, benchmarks):
    caps = {}
    for entry in entries:
        benchmark, _, value = entry.partition("=")
        if benchmark not in benchmarks or benchmark in caps or not value.isascii() or not value.isdecimal():
            raise ValueError("Use one BENCHMARK=TOKEN_CAP for each selected benchmark to adjust")
        caps[benchmark] = int(value)
        DebugBudget(output_tokens=caps[benchmark], per_call_output=caps[benchmark])
    return caps


def capacity_available(root):
    if disk_usage(root).free < 60 * 1024**3:
        return False
    memory_kib = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                      if line.startswith("MemAvailable:"))
    return memory_kib >= 60 * 1024**2 and max(os.getloadavg()[:2]) < 30


def provider_limits(run):
    counts = official_provider_counts(run)
    if any(ledger["insufficient_balance"] for ledger in counts):
        return "insufficient_balance"
    if any({"transport_unknown", "pending"} & ledger["counts"].keys() for ledger in counts):
        return "request_needs_reconciliation"
    for ledger in counts:
        if "http_error" not in ledger["counts"]:
            continue
        db_path = Path(ledger["path"]).resolve()
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM calls WHERE status='http_error' AND (error LIKE 'HTTP 429:%' "
                          "OR error LIKE 'HTTP 503:%') LIMIT 1").fetchone():
                return "provider_backoff"
    return None


def receipt_finished(path):
    try:
        receipt = read(path)
    except (FileNotFoundError, json.JSONDecodeError):
        return False
    return (isinstance(receipt, dict) and receipt.get("executed") is True and type(receipt.get("exit_code")) is int
            and bool(receipt.get("finished_at")))


def account_readiness(key):
    status = None
    with closing(HTTPSConnection("api.deepseek.com", timeout=15)) as connection:
        try:
            connection.request("GET", "/user/balance", headers={"Authorization": f"Bearer {key}"})
            response = connection.getresponse()
            status = response.status
            if status in (401, 403):
                return {"status": "credential_rejected", "http_status": status}
            if status == 200:
                raw = response.read(65537)
                data = json.loads(raw) if len(raw) <= 65536 else None
                if isinstance(data, dict) and type(data.get("is_available")) is bool:
                    return {"status": "available" if data["is_available"] else "balance_unavailable",
                            "http_status": status}
        except (OSError, HTTPException, ValueError):
            pass
    return {"status": "provider_unavailable", "http_status": status}


def wait_for_account(runner, max_wait_seconds):
    deadline = time.monotonic() + max_wait_seconds
    while not runner.blocked():
        result = account_readiness(runner.key)
        write_json(runner.root / "account-readiness.json", {**result, "checked_at": now(), "model_calls": 0})
        if result["status"] in {"available", "credential_rejected"}:
            return result["status"]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return result["status"]
        runner.stop.wait(min(60, remaining))
    return "stopped"


@dataclass(frozen=True)
class Runner:
    root: Path
    workspace: Path
    predecessor: Path
    stop: Event
    key: str = field(repr=False)
    environment: dict
    reserved_receipts: tuple[Path, ...] = ()
    preflight_only: bool = False
    pythonpaths: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def blocked(self):
        return self.stop.is_set() or (self.root / "STOP").exists()

    def admitting(self, concurrency):
        reserved = sum(not receipt_finished(path) for path in self.reserved_receipts)
        if not (self.predecessor / "lane-terminal.json").is_file():
            concurrency = max(1, concurrency - 1)
        return max(0, concurrency - reserved)

    def claim(self, job, receipt, row):
        with (self.workspace / ".frozen-development-dispatch.lock").open("a") as lock:
            flock(lock, LOCK_EX)
            if self.blocked():
                return False
            signature = identity(job)
            ignored = {signature: job["closed_runs"]} if "closed_runs" in job else None
            if already_started(self.workspace, {signature}, ignored=ignored):
                row["status"] = "existing_execution"
                return False
            row.update(executed=True, started_at=now())
            write_json(receipt, row)
            return True

    def dispatch(self, job):
        name = job["job_id"]
        row = {"job_id": name, "executed": False, "preflight_started": now()}
        receipt = self.root / f"{name}.receipt.json"
        if receipt.exists() or has_execution(self.root, name):
            return {**row, "status": "already_recorded", "finished_at": now()}
        command = [job["python"], "-m", "trustrsi", "run", "--config", job["config"], "--output-dir",
                   str(self.root), "--job-id", name, "--image", job["image"]]
        env = self.environment.copy()
        if "runtime_paths" in job:
            if recipe_hash(read(Path(job["config"]))) != job["recipe_sha256"]:
                raise ValueError("Priority continuation recipe differs from its frozen hash")
            env["PYTHONPATH"] = os.pathsep.join(job["runtime_paths"])
        elif additional := self.pythonpaths.get(job["source_benchmark"]):
            env["PYTHONPATH"] = os.pathsep.join(filter(None, (env.get("PYTHONPATH"), *additional)))
        with (self.root / f"{name}.preflight.log").open("xb") as log:
            preflight = subprocess.run([*command, "--check-only"], env=env,
                                       stdout=log, stderr=subprocess.STDOUT, check=False)
        row["preflight_exit"] = preflight.returncode
        if preflight.returncode == 0 and not self.preflight_only and self.claim(job, receipt, row):
            with (self.root / f"{name}.log").open("xb") as log:
                live = subprocess.run(command, env={**env, "DEEPSEEK_API_KEY": self.key},
                                      stdout=log, stderr=subprocess.STDOUT, check=False)
            row["exit_code"] = live.returncode
            if blocker := provider_limits(self.root / "runs" / name):
                row["provider_blocker"] = blocker
                if blocker == "insufficient_balance":
                    self.stop.set()
        row["finished_at"] = now()
        write_json(receipt, row)
        return row


def schedule(runner, jobs, concurrency, limit):
    queue = deque(jobs)
    pending = {}
    results = []
    used = 0
    backoff_until = 0.0
    with ThreadPoolExecutor(max_workers=concurrency) as workers:
        while pending or (queue and not runner.blocked() and used < limit):
            if not runner.blocked() and time.monotonic() >= backoff_until and capacity_available(runner.root):
                while len(pending) < runner.admitting(concurrency) and used + len(pending) < limit:
                    job = take_ready(queue, {item["source_benchmark"] for item in pending.values()})
                    if job is None:
                        break
                    pending[workers.submit(runner.dispatch, job)] = job
            if not pending:
                if queue and not runner.blocked():
                    time.sleep(10)
                continue
            done, _ = wait(pending, timeout=10, return_when=FIRST_COMPLETED)
            for future in done:
                job = pending.pop(future)
                row = future.result()
                results.append(row)
                used += runner.preflight_only or row['executed']
                if row.get("provider_blocker") == "provider_backoff":
                    backoff_until = time.monotonic() + 120
                print(json.dumps({**row, "source": job["source_benchmark"]}), flush=True)
            counts = Counter("completed" if row.get("exit_code") == 0 else "needs_repair" if row["executed"]
                             else "preflight_failed" if row.get("preflight_exit")
                             else "preflight_ready" if row.get("preflight_exit") == 0 else "not_dispatched"
                             for row in results)
            write_json(runner.root / "progress.json", {"scope": "development_only", "formal": False,
                       "concurrency": concurrency, "limit": limit, "processed": len(results), "counts": dict(counts),
                       "limit_used": used,
                       "active": sorted(job["job_id"] for job in pending.values()), "queued": len(queue)})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--benchmarks", nargs="+", required=True)
    parser.add_argument("--parallel", type=int, choices=(1, 2, 3, 4), default=3)
    parser.add_argument("--benchmark-pythonpath", action="append", default=[], metavar="BENCHMARK=DIRECTORY",
                        help="Append an optional dependency directory for one benchmark's preflight and run")
    parser.add_argument("--benchmark-python", action="append", default=[], metavar="BENCHMARK=VENV_PYTHON",
                        help="Use an isolated private interpreter for one benchmark's preflight and run")
    parser.add_argument("--retry-missing-httpx", action="append", default=[], metavar="PRIOR_JOB_ID",
                        help="Retry one sealed zero-call dependency failure under a repaired private interpreter")
    parser.add_argument("--benchmark-output-cap", action="append", default=[], metavar="BENCHMARK=TOKEN_CAP",
                        help="Widen an untouched benchmark's per-call ceiling with a new frozen recipe hash")
    parser.add_argument("--priority-continuations", type=Path,
                        help="Sealed source and holdout continuations to dispatch before untouched recipes")
    parser.add_argument("--reserve-for-receipt", type=Path, action="append", default=[],
                        help="Reserve one parallel slot until an existing development run finishes")
    parser.add_argument("--limit", type=int, help="Maximum online starts, or maximum checks in preflight-only mode")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify-only", action="store_true", help="Check frozen recipes and existing receipts")
    modes.add_argument("--preflight-only", action="store_true",
                       help="Check native dependencies and data without a credential or any model call")
    parser.add_argument("--key-file", type=Path, help="Private file containing the official DeepSeek API key")
    parser.add_argument("--wait-for-balance-minutes", type=int, default=0,
                        help="Wait for official account readiness before claiming any development job")
    args = parser.parse_args()
    if not 0 <= args.wait_for_balance_minutes <= 720:
        parser.error("Balance wait must be between 0 and 720 minutes")
    if args.wait_for_balance_minutes and (args.verify_only or args.preflight_only):
        parser.error("Offline modes do not check account readiness")
    previous, root = args.previous.resolve(), args.root.resolve()
    try:
        pythonpaths = benchmark_pythonpaths(args.benchmark_pythonpath, args.benchmarks)
        pythons = benchmark_python_overrides(args.benchmark_python, args.benchmarks, previous.parent)
        output_caps = benchmark_output_caps(args.benchmark_output_cap, args.benchmarks)
        rows, claimed = prepare(previous, root, args.benchmarks, output_caps, pythons, args.retry_missing_httpx)
        priority = []
        if args.priority_continuations:
            priority, occupied = priority_continuations(args.priority_continuations, root, previous.parent,
                                                        args.benchmarks)
            claimed.update(occupied)
            rows = priority + rows
            if len({identity(job) for job, _ in rows}) != len(rows) or len({job["job_id"] for job, _ in rows}) != len(rows):
                raise ValueError("Fresh and priority jobs may not share a combination or local job identity")
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    reserved = tuple(path.resolve() for path in args.reserve_for_receipt)
    if (len(reserved) != len(set(reserved)) or len(reserved) >= args.parallel
            or any(path.parent.parent != previous.parent or not path.name.endswith(".receipt.json")
                   or not path.is_file() for path in reserved)):
        parser.error("Reserved slots require distinct, existing run receipts in the same workspace")
    if args.verify_only:
        print(json.dumps({"model_calls": 0, "eligible": len(rows), "already_started": len(claimed),
                          "reserved_slots": sum(not receipt_finished(path) for path in reserved),
                          "benchmark_pythonpaths": pythonpaths,
                          "benchmark_pythons": pythons,
                          "missing_httpx_retries": args.retry_missing_httpx,
                          "benchmark_output_caps": output_caps,
                          "priority_continuations": len(priority),
                          "benchmarks": Counter(job["source_benchmark"] for job, _ in rows)}, ensure_ascii=False))
        return
    if not args.preflight_only and not (previous / "lane-terminal.json").is_file():
        if not (previous / "STOP").is_file():
            raise ValueError("Stop admissions in the predecessor while its active receipt settles")
        active = [read(path) for path in previous.glob("runs/*/manifest.json")
                  if (path.parent / "status.json").is_file() and read(path.parent / "status.json")["status"] == "running"]
        if any(job["source"]["name"] in args.benchmarks for job in active):
            raise ValueError("The new queue must use distinct benchmarks until the predecessor exits")
    if not rows:
        raise ValueError("No untouched development recipes remain")
    jobs, configs = zip(*rows, strict=True)
    limit = args.limit if args.limit is not None else len(jobs)
    if not 1 <= limit <= len(jobs):
        raise ValueError("The dispatch limit must fit the untouched frozen queue")
    key = ""
    if not args.preflight_only:
        key = args.key_file.read_text().strip() if args.key_file else os.environ.get("DEEPSEEK_API_KEY", "")
        if not key.startswith("sk-") or "\n" in key:
            raise ValueError("Official DeepSeek credential is unavailable")
    root.mkdir(mode=0o700)
    for job, config in zip(jobs, configs, strict=True):
        write_json(job["config"], config)
    write_json(root / "batch.json", {"scope": "development_only", "formal": False, "jobs": jobs,
               "scheduler": {"parallel": args.parallel, "reserved_receipts": [str(path) for path in reserved],
                             "previous_batch_sha256": digest(previous / "batch.json"),
                             "benchmark_pythonpaths": pythonpaths,
                             "benchmark_pythons": pythons,
                             "missing_httpx_retries": args.retry_missing_httpx,
                             "benchmark_output_caps": output_caps,
                             "priority_continuations": len(priority),
                             "preflight_only": args.preflight_only,
                             "distinct_benchmarks": True, "written_at": now()}})
    env = {name: value for name, value in os.environ.items() if name not in {"DEEPSEEK_API_KEY", "OPENAI_API_KEY"}}
    runner = Runner(root, previous.parent, previous, Event(), key, env, reserved, args.preflight_only, pythonpaths)
    if not args.preflight_only:
        readiness = wait_for_account(runner, args.wait_for_balance_minutes * 60)
        if readiness != "available":
            terminal = {"processed": 0, "limit": limit, "ended_at": now(), "stopped": True,
                        "stop_reason": readiness}
            write_json(root / "batch-result.json", [])
            write_json(root / "lane-terminal.json", terminal)
            raise SystemExit(2)
    results = schedule(runner, jobs, args.parallel, limit)
    write_json(root / "batch-result.json", results)
    used = len(results) if args.preflight_only else sum(row['executed'] for row in results)
    write_json(root / "lane-terminal.json", {"processed": len(results), "limit": limit, "limit_used": used, "ended_at": now(),
                                             "stopped": runner.blocked()})


if __name__ == "__main__":
    main()
