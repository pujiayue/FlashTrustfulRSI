"""Reuse a scored Terminal-Bench source submission before a provider stop."""

from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from trustrsi.core.plugins import Services
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .runtime.submission import unpack_submission
from .terminal_bench import TerminalBenchEnvironment, verify


_ENDPOINT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


class TerminalBenchSourcePrefix:
    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = self.original = _read(manifest)
        _require(
            digest(manifest) == binding["manifest_sha256"]
            and old["image"] == image and old["upstream_commit"] == upstream
            and old["source"]["name"] == "terminal_bench"
            and old["algorithm"]["name"] == "ace" and old["harness"] == "pi"
            and old["model"] == "deepseek-flash" and old["runs_formal_eval"] is False
            and not old.get("invocation_prefix") and not (run / "trust/selection.json").exists()
            and _read(run / "status.json")["status"] == "failed",
            "Expected a sealed Terminal-Bench developer interruption before native selection",
        )
        for key, value in recipe.items():
            if key != "invocation_prefix":
                _require(old.get(key) == value, f"Terminal-Bench continuation changed {key}")
        ledger = ledger_status(run / "provider-chat")
        (stopped,) = (row for row in ledger["calls"] if row["state"] != "success")
        identifier = stopped["call_id"]
        error = verified_http_interruption(run / "provider-chat/deepseek-debug.sqlite3", identifier, _ENDPOINT)
        _require(error["http_status"] == 402 and identifier.startswith("source-000002-"),
                 "Expected the recorded second source attempt to stop at the provider")
        self.failure = {"call_id": identifier, **error}
        self.usage = dict(requests=len(ledger["calls"]), input_tokens=ledger["accounted_input"],
                          output_tokens=ledger["accounted_output"])
        self.spent = settled_spend(run, self.usage["requests"])
        calls = Counter(
            call.rsplit("-", 1)[0] for call, *_ in settled(
                run, "chat", _ENDPOINT, witnessed_rejection=identifier, rejected_state="http_error"
            )
        )
        _require(set(calls) <= {"source-000001", "source-000002"}, "Unexpected stored role requests")
        self._verify_interrupted_source(identifier, calls["source-000002"])
        self.scored, self.witness = self._regrade(calls["source-000001"])
        self.used = False

    def _verify_interrupted_source(self, identifier, successes):
        terminal = self.source / "invocations/source-000002"
        inputs, process, result = (
            _read(terminal / name) for name in ("input.json", "process.json", "result.json")
        )
        requests = int(identifier.rsplit("-", 1)[-1])
        _require(
            signature(inputs) == result["input_sha256"]
            and not process["returncode"] and process["inference_calls"] == requests == successes + 1
            and process["wire_errors"] == [{"error_type": "TransportError", "calls": requests}]
            and result["document"]["status"] == "error",
            "Terminal-Bench stopped after unrelated or incomplete execution",
        )

    def _regrade(self, calls):
        run = self.source
        (trace, row), = (
            (path, row)
            for path in (run / "trust/native/trajectories").glob("*.json")
            for row in _read(path).get("trajectories", ())
        )
        target = run / "invocations/source-000001"
        paths = tuple(target / name for name in ("input.json", "process.json", "result.json"))
        inputs, process, result = map(_read, paths)
        raw = result["document"]
        event = row["messages"][-1]
        benchmark = create_benchmark(self.original["source"])
        (task,) = (task for name, pool in benchmark.load().items() if name in ("train", "dev")
                   for task in pool if task.task_id == event["task_id"])
        archive = Path(event["verifier_directory"]).resolve() / "submitted-app.tar"
        _require(
            archive.is_relative_to(run / "environment-terminal")
            and digest(archive) == event["submission_sha256"]
            and inputs["snapshot_id"] == event["snapshot_id"]
            and event["type"] == "HarborVerifier" and event["task_checksum"] == task.metadata["task_checksum"]
            and signature(inputs) == result["input_sha256"]
            and inputs.get("original_prompt", inputs["prompt"]) == task.question
            and process["inference_calls"] == calls > 0 and not process["wire_errors"] and not process["returncode"]
            and raw["status"] == row["status"] == "finished" and raw["output"] == row["output"]
            and raw["messages"] == row["messages"][1:-1],
            "Archived source submission does not match its native Terminal-Bench trajectory",
        )
        with TemporaryDirectory(prefix="trustrsi-terminal-source-") as temporary:
            root = Path(temporary)
            applied = TerminalBenchEnvironment(Services(
                root, config=self.original["environments"][0], native_benchmarks=[benchmark],
            ))
            applied.prepare([task])
            _require(applied.tasks[task.task_id] == (task, event["image_id"]),
                     "The original Terminal-Bench verifier image changed")
            submission = root / "submitted"
            submission.mkdir()
            unpack_submission(archive.read_bytes(), submission)
            rewards, report = verify(task, event["image_id"], applied.deps, submission, root)
        observed = {(case["name"], case["status"]) for case in report["tests"]}
        archived = {(case["name"], case["status"]) for case in event["test_results"]}
        _require(
            rewards == event["rewards"] == row["metrics"]
            and observed == archived,
            "The independent native Terminal-Bench score changed",
        )
        trajectory = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
        graded, = benchmark.grade((trajectory,))
        _require(graded.metrics == rewards, "Terminal-Bench grade hook disagrees with its verifier")
        checks = {str(path.relative_to(run)): digest(path) for path in (*paths, trace, archive)}
        return (event["snapshot_id"], task, graded), {"task_id": task.task_id, "scores": rewards, "witnesses": checks}

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if self.used:
                return await runtime(agent, task)
            snapshot, sealed_task, trajectory = self.scored
            _require(agent.snapshot.id == snapshot and task == sealed_task,
                     "Terminal-Bench source execution diverged from its sealed first submission")
            self.used = True
            return trajectory
        return run

    def verify_history(self, trust):
        archived = _read(self.source / "trust/events.json")
        _require(self.used and _read(trust / "events.json")[:len(archived)] == archived,
                 "Terminal-Bench did not consume the preserved native source result")
        write_json(trust / "continued-prefix.json", {
            "source": str(self.source), "reused_episodes": [self.witness],
            "replaced_failure": self.failure, "new_model_calls_in_replay": 0,
        })
