"""Continue a TravelPlanner editor from native graded tasks and its sealed checkout."""

from collections import deque
import json
from pathlib import Path
import re

from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .travelplanner_receipts import travelplanner_witnesses

_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


class _GradedEpisodes:
    def __init__(self, run, recipe, *, previous_rows=()):
        self.run = run
        benchmark = create_benchmark(recipe["source"])
        membership = benchmark.load()
        splits = ("train", "dev")
        self.tasks = {
            task.task_id: task for split in splits for task in membership[split]
        }
        self.auxiliary = tuple(settled(run, "judge", _CHAT))
        self.verify_grade = travelplanner_witnesses(
            run,
            benchmark,
            splits=splits,
            auxiliary=self.auxiliary,
        )
        entries = [
            (path, row)
            for path in sorted((run / "trust/native/trajectories").glob("*.json"))
            for row in _read(path).get("trajectories", ())
        ]
        self.native_rows = [row for _, row in entries]
        if tuple(self.native_rows[: len(previous_rows)]) != tuple(previous_rows):
            raise ValueError(
                "TravelPlanner continuation rewrote a prior scored episode"
            )
        self.records = deque(entries[len(previous_rows) :])
        self.ready = deque()
        self.proof = []
        self.request_ids = set()

    def confirm_invocation(self, invocation):
        if not self.records:
            raise ValueError(
                "A TravelPlanner source invocation lacks an archived score"
            )
        trace, row = self.records.popleft()
        event = row["messages"][-1]
        task = self.tasks[row["task"]["task_id"]]
        files = tuple(
            invocation / name for name in ("input.json", "process.json", "result.json")
        )
        original, _, result = map(_read, files)
        document = result["document"]
        if "native_result" in document:
            native = document["native_result"]
            document = {
                "status": "finished"
                if native["stop_reason"] == "completed"
                else "error",
                "output": native["answer"],
                "messages": native["messages"],
            }
        if (
            task.metadata["task_checksum"] != event["task_checksum"]
            or event["task_id"] != task.task_id
            or original["snapshot_id"] != event["snapshot_id"]
            or original.get("original_prompt", original["prompt"]) != task.question
            or signature(original) != result["input_sha256"]
            or document["status"] != row["status"]
            or row["status"] != "finished"
            or document["output"] != row["output"]
            or document["messages"] != row["messages"][1:-1]
        ):
            raise ValueError(
                "TravelPlanner source trajectory differs from its original request"
            )
        verdict, calls, _ = self.verify_grade(row, event["snapshot_id"])
        (receipt,) = verdict
        request_id = _read(receipt)["request_id"]
        if calls != 1 or request_id in self.request_ids:
            raise ValueError("TravelPlanner converter receipt was duplicated")
        self.request_ids.add(request_id)
        trajectory = native_adapter.records.decode(
            {key: value for key, value in row.items() if key != "task"},
            task=task,
        )
        self.ready.append((event["snapshot_id"], task, trajectory))
        self.proof.append(
            {
                "source_run": str(self.run),
                "source_invocation": invocation.name,
                "task_id": task.task_id,
                "snapshot_id": event["snapshot_id"],
                "scores": row["metrics"],
                "witnesses": {
                    str(path.relative_to(self.run)): digest(path)
                    for path in (*files, trace, receipt)
                },
            }
        )

    def verify_membership(self):
        if (
            self.records
            or not self.ready
            or self.request_ids != {row[0] for row in self.auxiliary}
        ):
            raise ValueError(
                "Unmatched original TravelPlanner source or converter receipts"
            )

    def extend(self, directory, recipe, calls):
        additional = _GradedEpisodes(directory, recipe, previous_rows=self.native_rows)
        for path in sorted((directory / "invocations").glob("source-*")):
            process = _read(path / "process.json")
            states = calls.pop(path.name, ())
            if (
                not states
                or set(states) != {"success"}
                or process["returncode"]
                or process.get("wire_errors")
                or process["inference_calls"] != len(states)
            ):
                raise ValueError(
                    "TravelPlanner intermediate source episode did not finish"
                )
            additional.confirm_invocation(path)
        if additional.records or additional.request_ids != {
            row[0] for row in additional.auxiliary
        }:
            raise ValueError("Incomplete intermediate TravelPlanner source evidence")
        self.native_rows = additional.native_rows
        self.ready.extend(additional.ready)
        self.proof.extend(additional.proof)
        return additional.auxiliary


class TravelPlannerSourcePrefix(InvocationPrefix):
    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        path = run / "manifest.json"
        original = _read(path)
        if (
            digest(path) != binding["manifest_sha256"]
            or original["source"]["name"] != "travelplanner"
            or original.get("environments")
            != [{"name": "travelplanner-native-runtime"}]
            or original["algorithm"]["name"] != "modular_rsi"
            or original["harness"]
            not in ("openclaw", "opencode", "miniagent", "hermes")
            or not re.fullmatch(r"worker-[0-9]{6}", binding["editor_rejection"])
        ):
            raise ValueError(
                "Expected a frozen TravelPlanner ModularRSI editor interruption"
            )
        self.archived = _GradedEpisodes(run, recipe)
        self.compact_new_edits = bool(
            binding.get("extension", {}).get("compact_new_edits")
        )
        self.normalize_duplicate_reply = bool(
            binding.get("extension", {}).get("normalize_duplicate_reply")
        )
        super().__init__(
            binding, recipe, image, upstream, archived_source=self.archived
        )
        self.archived.verify_membership()

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if not self.archived.ready:
                return await runtime(agent, task)
            snapshot, expected, trajectory = self.archived.ready.popleft()
            if agent.snapshot.id != snapshot or task != expected:
                raise ValueError(
                    "Native requests diverged before the TravelPlanner source prefix ended"
                )
            return trajectory

        return run

    def verify_history(self, directory):
        if self.archived.ready:
            raise ValueError("Some retained TravelPlanner source episodes were unused")
        super().verify_history(directory)
        write_json(
            directory / "continued-travelplanner-source.json",
            {
                "source": str(self.source),
                "source_episodes": self.archived.proof,
                "new_model_calls_in_replay": 0,
            },
        )
