"""Regrade a completed WorkBench source episode before a provider interruption."""

import ast
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from trustrsi.core.plugins import Services
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.integrations.flashrsi.runtime.validation import infrastructure_issues
from trustrsi.provider import write_json

from .workbench import WorkBenchEnvironment


_ENDPOINT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _invocation(directory, *, calls, status):
    paths = [directory / name for name in ("input.json", "process.json", "result.json")]
    inputs, process, result = map(_read, paths)
    document = result["document"]
    _require(
        result["input_sha256"] == signature(inputs) and process["returncode"] == 0
        and process["inference_calls"] == calls and document["status"] == status,
        "WorkBench source invocation differs from its recorded process",
    )
    return paths, inputs, process, document


class WorkBenchSourcePrefix:
    """Replay exactly one source task against its original local database and grade."""

    def __init__(self, binding, recipe, image, upstream):
        run = self.source = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        _require(
            digest(manifest) == binding["manifest_sha256"]
            and old["image"] == image and old["upstream_commit"] == upstream
            and old["source"]["name"] == "workbench"
            and old["algorithm"]["name"] == "evo_harness" and old["harness"] == "openclaw"
            and old["model"] == "deepseek-flash" and old["runs_formal_eval"] is False
            and not old.get("invocation_prefix") and not (run / "trust/selection.json").exists()
            and not (run / "trust/events.json").exists()
            and _read(run / "status.json")["status"] == "failed",
            "Expected the sealed WorkBench development failure before native selection",
        )
        for key, value in recipe.items():
            if key != "invocation_prefix":
                _require(old.get(key) == value, f"WorkBench continuation changed {key}")
        ledger = ledger_status(run / "provider-chat")
        (rejected,) = (row["call_id"] for row in ledger["calls"] if row["state"] != "success")
        failure = verified_http_interruption(run / "provider-chat/deepseek-debug.sqlite3", rejected, _ENDPOINT)
        _require(rejected == "source-000002-0001" and failure["http_status"] == 402,
                 "The second WorkBench task must stop before its first reply")
        replies = [name for name, *_ in settled(
            run, "chat", _ENDPOINT, witnessed_rejection=rejected, rejected_state="http_error",
        )]
        expected = [f"source-000001-{i:04d}" for i in range(1, len(replies) + 1)]
        _require(replies == expected and replies, "Unexpected archived WorkBench requests")
        _, _, stopped, _ = _invocation(run / "invocations/source-000002", calls=1, status="error")
        _require(stopped["wire_errors"] == [{"error_type": "TransportError", "calls": 1}],
                 "WorkBench did not stop at the archived provider error")
        self.usage = dict(requests=len(ledger["calls"]), input_tokens=ledger["accounted_input"],
                          output_tokens=ledger["accounted_output"])
        self.spent = settled_spend(run, self.usage["requests"])
        self.failure = {"call_id": rejected, **failure}
        self.snapshot, self.task, self.trajectory, self.witness = self._regrade(old, len(replies))
        self.used = False

    def _regrade(self, recipe, calls):
        run = self.source
        paths, inputs, _, document = _invocation(run / "invocations/source-000001", calls=calls, status="finished")
        path = run / "environment-workbench/000001.json"
        archived = _read(path)
        event = archived["event"]
        snapshot = inputs["snapshot_id"]
        initial = native_adapter.snapshots.load_verified(run / "trust/initial.json", snapshot_id=snapshot)
        expected_files = {key: sha256(file.content).hexdigest() for key, file in initial.files.items()}
        benchmark = create_benchmark(recipe["source"])
        task = benchmark.load()["train"][0]
        _require(
            event["type"] == "WorkBenchVerifier"
            and event["task_id"] == task.task_id
            and inputs.get("original_prompt", inputs["prompt"]) == task.question
            and event["task_checksum"] == task.metadata["task_checksum"]
            and event["data_checksum"] == task.metadata["data_checksum"]
            and archived["snapshot_id"] == event["snapshot_id"] == snapshot
            and archived["runtime"] == inputs["environment"]
            and document["usage"]["trustrsi_materialized_files"] == expected_files
            and not infrastructure_issues(document),
            "WorkBench grade does not match the archived task and snapshot",
        )
        config, = recipe["environments"]
        with TemporaryDirectory(prefix="trustrsi-workbench-source-") as temporary:
            directory = Path(temporary)
            environment = WorkBenchEnvironment(Services(directory, config=config))
            environment.prepare([task])
            _require(environment.identity == archived["runtime"], "WorkBench runtime identity changed")
            native = environment.tasks[task.task_id]
            with closing(environment._start(native, directory)) as session:
                for observation in archived["tools"]:
                    request = observation["request"]
                    response = session.request({"operation": "call", "name": request["tool_name"],
                                                "arguments": request["arguments"]})
                    _require(response == observation["response"], "WorkBench replay changed a tool observation")
                reference = ast.literal_eval(native._rows_by_id[task.task_id]["outcome"])
                grade = session.request({"operation": "grade", "reference": reference})
        _require(set(grade) == {"metrics", "actions"} and grade == {key: event[key] for key in grade},
                 "WorkBench replay changed the independent grade")
        messages = tuple(item for item in document["messages"] if item.get("type") not in
                         {"WorkBenchVerifier", "WorkBenchTool"})
        record = {key: value for key, value in document.items() if key != "task"}
        record["messages"] = (*messages, *archived["tools"], event)
        trajectory = native_adapter.records.decode(record, task=task)
        (graded,) = benchmark.grade((trajectory,))
        _require(graded.metrics == grade["metrics"], "Native WorkBench grader disagrees with its verifier")
        witnesses = {str(item.relative_to(run)): digest(item) for item in (*paths, path, run / "trust/initial.json")}
        return snapshot, task, graded, {"task_id": task.task_id, "scores": dict(graded.metrics),
                                       "witnesses": witnesses}

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if self.used:
                return await runtime(agent, task)
            _require(agent.snapshot.id == self.snapshot and task == self.task,
                     "Native WorkBench run changed the first source task or snapshot")
            self.used = True
            return self.trajectory
        return run

    def verify_history(self, trust):
        _require(self.used, "Original WorkBench source result was not consumed")
        write_json(trust / "continued-prefix.json", {
            "source": str(self.source), "reused_episodes": [self.witness],
            "replaced_failure": self.failure, "new_model_calls_in_replay": 0,
        })
