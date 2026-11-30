"""Resume LiveMathBench source runs from verified actor and judge episodes."""

from collections import deque
from dataclasses import replace
import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.evidence.worker_path import SkillPathFeedback
from trustrsi.evidence.worker_reply import SealedWorkerReply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .livemath_receipts import verified_live_math_episode


def _read(path):
    return json.loads(path.read_bytes())


class _LiveMathSource:
    """Reuse whole scored source episodes while preserving their original evidence."""

    def _open(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old, state = _read(manifest), _read(run / "status.json")
        if (
            set(binding) != {"directory", "manifest_sha256", self.binding_name}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("livemathbench", *self.profile)
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["worker"]["type"] != self.worker_type
            or old["upstream_commit"] != upstream or old["image"] != image or old.get("invocation_prefix")
            or old["environments"] != [{"name": "livemathbench-native-runtime"}]
            or (run / "trust/selection.json").exists() or state["status"] != "failed" or state["error_type"] != self.error_type
            or any(old.get(key) != value for key, value in recipe.items() if key != "invocation_prefix")
        ):
            raise ValueError("Expected the original interrupted LiveMathBench development recipe")
        endpoint = "https://api.deepseek.com/chat/completions"
        actors = tuple(settled(run, "chat", endpoint))
        judges = tuple(settled(run, "judge", endpoint))
        initial = native_adapter.snapshots.load_verified(run / "trust/initial.json")
        bench = create_benchmark(old["source"])
        self.run = run
        calls = (*actors, *judges)
        self.usage = {"requests": len(calls), "input_tokens": sum(row[3] for row in calls),
                      "output_tokens": sum(row[4] for row in calls)}
        self.spent = settled_spend(run, len(calls))
        return old, state, initial, bench, actors, judges

    def _seal_episodes(self, bench, snapshot, rows, actors, judges):
        splits = bench.load()
        judge_map = {row[0]: (row[1], row[2]) for row in judges}
        all_tasks = {task.task_id: task for split in ("dev", "train") for task in splits[split]}
        self.episodes, self.witnesses, judge_names = deque(), [], []
        paths = sorted((self.run / "environment-livemathbench").glob("*.json"))
        for sequence, (row, path) in enumerate(zip(rows, paths, strict=True), 1):
            if path.name != f"{sequence:06d}.json":
                raise ValueError("LiveMathBench source episodes are out of order")
            observed = _read(path)
            task = all_tasks[observed["task_id"]]
            files = verified_live_math_episode(self.run, task, bench, row, "source", 2 * sequence - 1,
                                               path, snapshot, actors, judge_map)
            judge_names.extend(call["id"] for call in observed["judge_calls"])
            decoded = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
            graded, = bench.grade((decoded,))
            if graded.metrics != row["metrics"]:
                raise ValueError("The original LiveMathBench score differs from its reconstructed native grade")
            self.episodes.append((snapshot, task, decoded))
            self.witnesses.extend({"path": str(p), "sha256": digest(p)} for p in files)
        expected = {f"source-{i:06d}" for i in range(1, len(rows) * 2 + 1)}
        if (expected != {p.name for p in (self.run / "invocations").glob("source-*")}
                or expected != {row[0].rsplit("-", 1)[0] for row in actors if row[0].startswith("source-")}
                or judge_names != [row[0] for row in judges]):
            raise ValueError("Unmatched actor or judge receipts in the archived LiveMathBench source")

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - used for key, used in self.usage.items()})

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if not self.episodes:
                return await runtime(agent, task)
            snapshot, expected, row = self.episodes.popleft()
            if task != expected or agent.snapshot.id != snapshot:
                raise ValueError("LiveMathBench source replay changed its snapshot or episode order")
            return row
        return run


class LiveMathSkillPathPrefix(_LiveMathSource):
    """Preserve the source evidence that led to the rejected skill patch."""

    binding_name = "livemath_skill_path"
    profile = "skillopt", "pi"
    worker_type = "llm"
    error_type = "ValueError"

    def __init__(self, binding, recipe, image, upstream):
        _, state, initial, bench, actors, judges = self._open(binding, recipe, image, upstream)
        workers = tuple(row for row in actors if row[0].startswith("text-worker-"))
        if ([row[0] for row in workers] != [f"text-worker-{i:08d}" for i in range(1, 5)]
                or not workers[-1][1]["messages"][-1]["content"].startswith("[SkillOpt: rank]")):
            raise ValueError("Expected two reflections, the rejected consolidation and its obsolete ranking")
        self.path_feedback = SkillPathFeedback(self.run, state["error"], initial.component_rules["skill"])
        if self.path_feedback.rejected[0] != workers[2][0] or len(self.path_feedback.replies) != 2:
            raise ValueError("The rejected skill path did not come from the recorded consolidation")
        splits = bench.load()
        traces = self.run / "trust/native/trajectories"
        rows = []
        for stem, split in (("00001-baseline", "dev"), ("00002-train", "train")):
            source = _read(traces / f"{stem}.json")
            entries = source["trajectories"]
            if (source["snapshot_id"] != initial.id or len(entries) != len(splits[split])
                    or {row["task"]["task_id"] for row in entries} != {task.task_id for task in splits[split]}):
                raise ValueError("The preserved LiveMathBench grades differ from the frozen splits")
            rows.extend(entries)
        self._seal_episodes(bench, initial.id, rows, actors, judges)
        self.events = _read(self.run / "trust/events.json")[:4]
        if [item["kind"] for item in self.events] != ["baseline", "train", "worker", "worker"]:
            raise ValueError("Expected the original baseline, training and two reusable reflections")

    def verify_history(self, directory):
        if (self.episodes or not self.path_feedback.corrected
                or _read(directory / "events.json")[:len(self.events)] != self.events):
            raise ValueError("LiveMathBench did not restore the complete prefix and correct the rejected merge")
        write_json(directory / "continued-livemath-skill-path.json", {
            "source": str(self.run), "sealed_source_files": self.witnesses, "reused_episodes": 3,
            "model_calls_in_replay": 0, "replaced_worker_request": self.path_feedback.rejected[0],
        })


class LiveMathAnalysisPrefix(_LiveMathSource, InvocationPrefix):
    """Replay original contrasts and repair only the terminal analysis punctuation."""

    binding_name = "livemath_analysis_punctuation"
    profile = "modular_rsi", "openclaw"
    worker_type = "miniagent"
    error_type = "JSONDecodeError"

    def __init__(self, binding, recipe, image, upstream):
        old, state, initial, bench, actors, judges = self._open(binding, recipe, image, upstream)
        if old["worker"]["output_format"] != "modular_json_envelope":
            raise ValueError("Expected the original native ModularRSI analysis contract")
        files = sorted((self.run / "trust/native/trajectories").glob("*-contrast.json"))
        traces = [_read(path) for path in files]
        if len(traces) != 14 or any(row["snapshot_id"] != initial.id or len(row["trajectories"]) != 1 for row in traces):
            raise ValueError("Expected fourteen original contrasts against the initial snapshot")
        self._seal_episodes(bench, initial.id, [row["trajectories"][0] for row in traces], actors, judges)
        self.source = self.history = self.run
        self.pending, self.extra, self.tails = {}, {}, {}
        self.used, self.restored_turns = set(), set()
        folders = sorted((self.run / "invocations").glob("worker-*"))
        calls = [row for row in actors if not row[0].startswith("source-")]
        if ([path.name for path in folders] != [f"worker-{i:06d}" for i in range(1, 8)]
                or [row[0] for row in calls] != [f"{path.name}-0001" for path in folders]):
            raise ValueError("ModularRSI worker replay requires exactly seven sealed analyses")
        for folder, receipt in zip(folders, calls, strict=True):
            names = ("input.json", "process.json", "result.json")
            inputs, process, result = (_read(folder / name) for name in names)
            native = result["document"]["native_result"]
            choice, = receipt[2]["choices"]
            if (signature(inputs) != result["input_sha256"] or process["returncode"] or process["inference_calls"] != 1
                    or inputs["prompt"].splitlines()[0] != "[ModularRSI: analyze]" or inputs["editing"]
                    or native["stop_reason"] != "completed" or choice["finish_reason"] != "stop"
                    or native["answer"] != choice["message"]["content"] or native["answer"].strip() not in ("[]", "[])")):
                raise ValueError("Original ModularRSI analysis differs from its official provider reply")
            self.pending[folder.name] = {name: digest(folder / name) for name in names}
        self.worker_reply = SealedWorkerReply.load(self.run, folders[-1].name, "modular_empty_list_parenthesis", state["error"])
        self.legacy_modular_contract = False

    def verify_history(self, directory):
        if self.episodes:
            raise ValueError("The original ModularRSI contrasts must be consumed")
        super().verify_history(directory)
        write_json(directory / "continued-livemath-analysis.json", {
            "source": str(self.run), "sealed_source_files": self.witnesses, "reused_episodes": 14,
            "normalized_worker_request_sha256": self.worker_reply.request_sha256, "model_calls_in_replay": 0,
        })
