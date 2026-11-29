"""Regrade a completed WorkBench source episode before a provider interruption."""

import ast
from base64 import b64decode
from collections import deque
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from trustrsi.core.plugins import Services
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.integrations.flashrsi.runtime.validation import infrastructure_issues
from trustrsi.provider import write_json

from .workbench import WorkBenchEnvironment


_ENDPOINT = "https://api.deepseek.com/chat/completions"
# WorkBench commit 5f5ab66 added optional call-count hints. With hints disabled,
# the frozen tools and independent grading operations are identical.
_CALL_HINT_RUNTIME = (
    "c55956e83914a0b5050fbe80502ba0f5afc23851227d9b056cf02c0db6cf8b39",
    "f9f1e30e74c3d4502841fb2ca0d96c05f9d2d528bbecb5ad8c6c46b51937e711",
)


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


def _regrade_episode(run, recipe, benchmark, task, invocation, calls, *, compatible_runtime=()):
    paths, inputs, _, document = _invocation(invocation, calls=calls, status="finished")
    path = run / "environment-workbench" / (invocation.name[7:] + ".json")
    archived = _read(path)
    event = archived["event"]
    snapshot = inputs["snapshot_id"]
    initial = native_adapter.snapshots.load_verified(run / "trust/initial.json", snapshot_id=snapshot)
    expected_files = {key: sha256(file.content).hexdigest() for key, file in initial.files.items()}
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
        recorded_runtime = archived["runtime"]
        implementations = (recorded_runtime["implementation_sha256"], environment.identity["implementation_sha256"])
        if implementations == compatible_runtime and not config.get("report_remaining_calls"):
            recorded_runtime = {**recorded_runtime, "implementation_sha256": implementations[1]}
        _require(environment.identity == recorded_runtime, "WorkBench runtime identity changed")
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
                                   "witnesses": witnesses, "runtime_implementations": implementations}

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
        benchmark = create_benchmark(recipe["source"])
        return _regrade_episode(self.source, recipe, benchmark, benchmark.load()["train"][0],
                                self.source / "invocations/source-000001", calls)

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


class _ArchivedWorkBenchContrasts:
    """Confirm source contrasts by replaying native state locally."""

    auxiliary = ()

    def __init__(self, run, recipe, *, witnessed_rejection=None, trace_roles=("contrast",), compatible_runtime=()):
        self.run, self.recipe = run, recipe
        self.compatible_runtime = compatible_runtime
        self.benchmark = create_benchmark(recipe["source"])
        splits = self.benchmark.load()
        self.tasks = {task.task_id: task for role in ("train", "dev") for task in splits[role]}
        self.archived = deque(
            (entry, row)
            for entry in sorted((run / "trust/native/trajectories").glob("*.json"))
            if entry.stem.partition("-")[2] in trace_roles
            for row in _read(entry)["trajectories"]
        )
        self.calls = {row[0] for row in settled(run, "chat", _ENDPOINT, witnessed_rejection=witnessed_rejection)
                      if row[0].startswith("source-")}
        self.ready = deque()
        self.proofs = []
        self.editor_checkpoint_additions = {}

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                return await runtime(agent, task)
            snapshot, expected, result = self.ready.popleft()
            _require(agent.snapshot.id == snapshot and task == expected,
                     "Native WorkBench task or snapshot differs from its sealed execution")
            return result

        return run

    def confirm_paid_invocation(self, invocation, process, count):
        _require(
            count > 0 and process["inference_calls"] == count and not process["returncode"]
            and all(row["error_type"] == "ValueError" for row in process.get("wire_errors", ())),
            "WorkBench contrast did not finish with settled official requests",
        )
        ids = {
            f"{invocation.name}-{ordinal:04d}" for ordinal in range(1, count + 1)
        }
        _require(ids <= self.calls, "The WorkBench target request sequence changed")
        self.calls.difference_update(ids)
        trace, record = self.archived.popleft()
        task = self.tasks[record["task"]["task_id"]]
        snapshot, task, row, proof = _regrade_episode(
            self.run, self.recipe, self.benchmark, task, invocation, count,
            compatible_runtime=self.compatible_runtime,
        )
        leading, *messages = record["messages"]
        _require(leading.get("type") == "RunConfig" and leading.get("snapshot_id") == snapshot
                 and native_adapter.trajectory_record(row) == {**record, "messages": messages},
                 "WorkBench contrast changed after independent native regrade")
        self.ready.append((snapshot, task, row))
        proof["source"] = str(self.run)
        proof["witnesses"][str(trace.relative_to(self.run))] = digest(trace)
        self.proofs.append(proof)

    def extend(self, run, recipe, calls, extension):
        """Regrade newly observed contrasts while retaining the original ones."""
        terminal = extension["terminal_editor"]
        editor = run / "invocations" / terminal
        kinds = calls[terminal]
        _require(
            set(extension) - {"preceding", "withhold_full_file_write"}
            == {"directory", "manifest_sha256", "terminal_editor", "editor_result_sha256"}
            and terminal.startswith("worker-")
            and terminal == max(path.name for path in (run / "invocations").glob("worker-*"))
            and extension["editor_result_sha256"] == digest(editor / "result.json")
            and kinds and kinds == ["success"] * (len(kinds) - 1) + ["invalid_response"],
            "WorkBench extension must end at a sealed editor rejection",
        )
        continued = _ArchivedWorkBenchContrasts(run, recipe, witnessed_rejection=f"{terminal}-{len(kinds):04d}")
        original = _read(editor / "input.json")["edit_inputs"]
        edited = _read(editor / "result.json")["document"]["edited_files"]
        added = edited.keys() - original.keys()
        if added:
            probe = "runtime/hermes_native/.__probe"
            _require(added == {probe} and any(
                Path(name).parent == Path(probe).parent and entry["mode"] & 0o200
                for name, entry in original.items()
            ), "Unexpected new file in WorkBench editor checkout")
            content = b64decode(edited[probe]["data"], validate=True)
            _require(content == b"test-writable\n", "Unexpected WorkBench write probe")
            rejection = f"{terminal}-{len(kinds):04d}"
            replies = settled(run, "chat", _ENDPOINT, witnessed_rejection=rejection)
            writes = [
                call for name, _, response, *_ in replies if name.startswith(terminal + "-")
                for choice in response["choices"] for call in choice["message"].get("tool_calls") or ()
                if call["function"]["name"] == "write_file"
                and json.loads(call["function"]["arguments"])
                == {"path": probe, "content": content.decode()}
            ]
            _require(len(writes) == 1, "Missing sealed WorkBench probe write")
            self.editor_checkpoint_additions[terminal] = {probe: sha256(content).hexdigest()}
        for _, _, original in self.ready:
            _, row = continued.archived.popleft()
            _require(native_adapter.trajectory_record(original) == row,
                     "A retained WorkBench contrast changed in the intermediate run")
        for invocation in sorted((run / "invocations").glob("source-*")):
            states = calls.pop(invocation.name)
            _require(set(states) == {"success"}, "Unsettled WorkBench contrast transport")
            continued.confirm_paid_invocation(invocation, _read(invocation / "process.json"), len(states))
        _require(not continued.calls and not continued.archived and continued.ready,
                 "Unmatched WorkBench observations in the continuation")
        self.ready.extend(continued.ready)
        self.proofs.extend(continued.proofs)
        return ()


class WorkBenchAnalysisPrefix(InvocationPrefix):
    """Reuse a sealed contrast set and request a missing worker field from the model."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        old = _read(run / "manifest.json")
        state = _read(run / "status.json")
        _require(old["source"]["name"] == "workbench" and old["harness"] == "hermes"
                 and old["algorithm"]["name"] == "modular_rsi" and not old["worker"].get("output_format")
                 and state.get("error") == "finding must cite an editable file and supplied tasks"
                 and set(binding) - {"extension"} == {"directory", "manifest_sha256", "workbench_analysis_prefix"},
                 "Expected a terminal WorkBench native analysis rejection")
        worker = run / "invocations/worker-000001"
        request = _read(worker / "input.json")
        document = _read(worker / "result.json")["document"]["native_result"]
        findings = json.loads(document["answer"])
        _require(
            request["prompt"].startswith("[ModularRSI: analyze]") and not request["editing"]
            and document["stop_reason"] == "completed"
            and isinstance(findings, list) and findings
            and all(isinstance(row, dict) and set(row) == {"target", "task_ids", "rationale"}
                    and row["target"] in request["prompt"]
                    and row["task_ids"] and all(task in request["prompt"] for task in row["task_ids"])
                    for row in findings),
            "Expected the analysis worker to omit only its proposed change",
        )
        self.archived = _ArchivedWorkBenchContrasts(run, recipe)
        budget = recipe["budget"]
        if budget != old["budget"]:
            extension = binding.get("extension", {})
            _require(extension.get("withhold_full_file_write") is True and extension.get("preceding")
                     and {**old["budget"], "requests": budget["requests"], "input_tokens": budget["input_tokens"]}
                     == budget and budget["requests"] > old["budget"]["requests"]
                     and budget["input_tokens"] >= old["budget"]["input_tokens"],
                     "WorkBench only expands request and input budgets after a witnessed editor stop")
        original_recipe = {**recipe, "budget": old["budget"]}
        super().__init__(binding, original_recipe, image, upstream, archived_source=self.archived)
        self.compact_new_edits = bool(binding.get("extension", {}).get("withhold_full_file_write"))
        _require(not self.archived.calls and not self.archived.archived and self.archived.ready
                 and self.original_names == {"worker-000001"},
                 "Unmatched WorkBench contrast or analysis receipts")

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archived.bind(runtime)

    def verify_history(self, directory):
        _require(not self.archived.ready, "A sealed WorkBench contrast was not consumed")
        super().verify_history(directory)
        write_json(directory / "continued-workbench-analysis.json", {
            "source": str(self.source), "source_episodes": self.archived.proofs,
            "rejected_worker": "worker-000001", "missing_field": "change",
            "intermediate_run": str(self.history) if self.history != self.source else None,
            "new_model_calls_in_replay": 0,
        })


class WorkBenchSkillPathPrefix(InvocationPrefix):
    """Regrade WorkBench state before correcting a rejected SkillOpt file path."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        _require(digest(manifest) == binding["manifest_sha256"]
                 and old["source"]["name"] == "workbench"
                 and old["algorithm"]["name"] == "skillopt" and old["harness"] == "pi"
                 and set(binding) == {"directory", "manifest_sha256", "repair_skill_path"},
                 "Expected a sealed WorkBench SkillOpt path rejection on Pi")
        self.archived = _ArchivedWorkBenchContrasts(
            run, recipe, trace_roles=("baseline", "train"), compatible_runtime=_CALL_HINT_RUNTIME,
        )
        super().__init__(binding, recipe, image, upstream, archived_source=self.archived)
        _require(not self.archived.calls and not self.archived.archived and self.archived.ready,
                 "Unmatched WorkBench SkillOpt source evidence")

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archived.bind(runtime)

    def verify_history(self, directory):
        _require(not self.archived.ready, "A sealed WorkBench SkillOpt source task was not consumed")
        super().verify_history(directory)
        write_json(directory / "continued-workbench-skill-path.json", {
            "source": str(self.source), "source_episodes": self.archived.proofs,
            "new_model_calls_in_replay": 0,
        })
