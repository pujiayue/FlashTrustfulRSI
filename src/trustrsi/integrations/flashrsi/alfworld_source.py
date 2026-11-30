"""Verify sealed ALFWorld games before continuing the native optimizer."""

from collections import deque
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from trustrsi.core.plugins import Services
from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .alfworld import ALFWorldEnvironment, NativeSession


# c6b4dde moved the process lifecycle to NativeProcess. The original child
# script, game inputs, tool observations and grade are still verified below.
_PROCESS_RUNTIME_CHANGE = (
    "725707f2d743f24fcd90962bd6fcd9e7230500aca32bf3f38f894cba6c975ea9",
    "03debfca53c3c26eb9e25a54d35e3d451a5602d1ffccfe11976bec8e65be2d50",
)


def _read(path):
    return json.loads(path.read_bytes())


class _ALFWorldReplay(InvocationPrefix):
    auxiliary = ()

    def __init__(self, binding, recipe, image, upstream, *, algorithm, harness, correction):
        run = self.run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        m = _read(manifest)
        config, = m["environments"]
        if (digest(manifest) != binding["manifest_sha256"]
                or (m["source"]["name"], m["algorithm"]["name"], m["harness"]) != ("alfworld", algorithm, harness)
                or config["name"] != "alfworld-native-runtime"
                or set(binding) != {"directory", "manifest_sha256", correction}):
            raise ValueError("Expected an authorized correction to a sealed ALFWorld run")
        self.benchmark = create_benchmark(recipe["source"])
        splits = self.benchmark.load()
        self.tasks = {t.task_id: t for name in ("train", "dev") for t in splits[name]}
        heldout = [t for a in recipe["audits"] for t in create_benchmark(a["benchmark"]).load()["test"]]
        self.archived = deque((f, row) for f in sorted((run / "trust/native/trajectories").glob("*.json"))
                              for row in _read(f).get("trajectories", ()))
        self.calls = {name for name, *_ in settled(run, "chat", "https://api.deepseek.com/chat/completions")
                      if name.startswith("source-")}
        self.ready, self.proofs = deque(), []
        with TemporaryDirectory(prefix="trustrsi-alfworld-archive-") as folder:
            self.environment = ALFWorldEnvironment(Services(Path(folder), config=config))
            self.environment.prepare([*self.tasks.values(), *heldout])
            super().__init__(binding, recipe, image, upstream, archived_source=self)
        if self.calls or self.archived or not self.ready:
            raise ValueError("Unmatched native ALFWorld source evidence")

    def confirm_paid_invocation(self, directory, process, count):
        invocations = {f"{directory.name}-{i:04d}" for i in range(1, count + 1)}
        if not invocations or not invocations <= self.calls or process["returncode"] or (
                process["inference_calls"] != count or process.get("wire_errors")):
            raise ValueError("Invalid official request order for ALFWorld source invocation")
        trace, row = self.archived.popleft()
        task = self.tasks[row["task"]["task_id"]]
        inputs_path = directory / "input.json"
        result_path = directory / "result.json"
        trace_path = self.run / "environment-alfworld" / (directory.name[7:] + ".json")
        inputs, result, receipt = map(_read, (inputs_path, result_path, trace_path))
        document = result["document"]
        event = receipt["event"]
        snapshot = inputs["snapshot_id"]
        native_snapshot = native_adapter.snapshots.load_verified(self.run / "trust/initial.json", snapshot_id=snapshot)
        current = self.environment.identity
        previous = receipt["runtime"]
        implementations = previous["implementation_sha256"], current["implementation_sha256"]
        expected = ({**previous, "implementation_sha256": implementations[1]}
                    if implementations == _PROCESS_RUNTIME_CHANGE else previous)
        original_prompt = (task.question + "\nInitial environment observation:\n" + json.dumps(receipt["initial"])
                           + f"\nAt most {current['max_steps']} environment steps.")
        materialized = {name: sha256(file.content).hexdigest() for name, file in native_snapshot.files.items()}
        messages = [m for m in document["messages"] if m.get("type") not in ("ALFWorldVerifier", "ALFWorldStep")]
        if (current != expected or inputs["environment"] != previous or result["input_sha256"] != signature(inputs)
                or inputs["original_prompt"] != original_prompt or event["type"] != "ALFWorldVerifier"
                or receipt["snapshot_id"] != snapshot or row["messages"][0]["snapshot_id"] != snapshot
                or event["task_id"] != task.task_id or event["task_checksum"] != task.metadata["task_checksum"]
                or event["game_sha256"] != task.metadata["game_sha256"]
                or document["usage"]["trustrsi_materialized_files"] != materialized
                or document["status"] != row["status"] or row["status"] != "finished"
                or row["task"] != native_adapter.records.task_record(task) or row["output"] != document["output"]
                or row["messages"][1:] != [*messages, *receipt["steps"], event]):
            raise ValueError("Archived ALFWorld trajectory differs from the frozen game or native result")

        with TemporaryDirectory(prefix="trustrsi-alfworld-game-") as folder:
            gamefile = Path(folder) / "game.tw-pddl"
            gamefile.write_bytes(self.environment.games[task.task_id].read_bytes())
            setup = {"gamefile": str(gamefile), **{k: current[k] for k in ("max_steps", "seed", "admissible_commands")}}
            with closing(NativeSession(self.environment.python, self.environment.script, setup, folder)) as session:
                if session.initial != receipt["initial"]:
                    raise ValueError("Frozen ALFWorld game initial state changed")
                for item in receipt["steps"]:
                    if session.request({"operation": "step", "action": item["action"]}) != item["response"]:
                        raise ValueError("Frozen ALFWorld game observation changed")
                verdict = session.request({"operation": "grade"})
        if verdict != {k: event[k] for k in ("won", "steps")}:
            raise ValueError("Independent ALFWorld native grade changed")
        original = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
        graded, = self.benchmark.grade((original,))
        if graded.metrics != row["metrics"]:
            raise ValueError("Native ALFWorld benchmark returned a different score")
        self.ready.append((snapshot, task, graded))
        self.calls.difference_update(invocations)
        self.proofs.append({"task_id": task.task_id, "scores": row["metrics"], "runtime_implementations": implementations,
                            "witnesses": {str(f.relative_to(self.run)): digest(f) for f in (
                                trace, inputs_path, result_path, directory / "process.json", trace_path,
                            )}})

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                return await runtime(agent, task)
            snapshot, expected, result = self.ready.popleft()
            if task != expected or agent.snapshot.id != snapshot:
                raise ValueError("Native ALFWorld task or snapshot differs from its sealed execution")
            return result

        return run

    def verify_history(self, directory):
        if self.ready:
            raise ValueError("A sealed ALFWorld game was not consumed")
        super().verify_history(directory)
        write_json(directory / self.receipt_name, {
            "source": str(self.run), "source_episodes": self.proofs, "new_model_calls_in_replay": 0,
        })


class ALFWorldSkillPathPrefix(_ALFWorldReplay):
    receipt_name = "continued-alfworld-skill-path.json"

    def __init__(self, binding, recipe, image, upstream):
        super().__init__(binding, recipe, image, upstream, algorithm="skillopt", harness="pi",
                         correction="repair_skill_path")


class ALFWorldAnalysisPrefix(_ALFWorldReplay):
    receipt_name = "continued-alfworld-analysis.json"
    worker_reply_rule = "missing_analysis_list_opening"

    def __init__(self, binding, recipe, image, upstream):
        if binding["worker_reply_repair"] != {"invocation": "worker-000004", "rule": self.worker_reply_rule}:
            raise ValueError("Expected the sealed ALFWorld analysis with a missing opening bracket")
        super().__init__(binding, recipe, image, upstream, algorithm="modular_rsi", harness="openclaw",
                         correction="worker_reply_repair")
