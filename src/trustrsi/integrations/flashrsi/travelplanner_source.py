"""Continue a TravelPlanner editor from native graded tasks and its sealed checkout."""

from collections import deque
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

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
        self.unfinished_target = None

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
        checks = {
            "task_checksum": task.metadata["task_checksum"] == event["task_checksum"],
            "task_id": event["task_id"] == task.task_id,
            "snapshot_id": original["snapshot_id"] == event["snapshot_id"],
            "prompt": original.get("original_prompt", original["prompt"])
            == task.question,
            "input_sha256": signature(original) == result["input_sha256"],
            "status": document["status"] == row["status"] == "finished",
            "output": document["output"] == row["output"],
            "messages": document["messages"] == row["messages"][1:-1],
        }
        differences = [field for field, valid in checks.items() if not valid]
        if differences:
            raise ValueError(
                f"TravelPlanner archived {invocation.name} differs in {', '.join(differences)}"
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

    def _retain_converter_error(self, invocation, receipt, archived):
        from flashrsi.benchmarks.travelplanner._prompts import CONVERSION_PREFIX
        from .travelplanner import parse_plan

        files = tuple(
            invocation / name for name in ("input.json", "process.json", "result.json")
        )
        original, _, result = map(_read, files)
        document = result["document"]
        task = self.tasks[archived["task_id"]]
        call_id = archived["request_id"]
        (provider_row,) = (row for row in self.auxiliary if row[0] == call_id)
        _, request, reply, *_ = provider_row
        expected = [
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": CONVERSION_PREFIX + "Text:\n" + document["output"] + "\nJSON:\n"},
        ]
        snapshot = original["snapshot_id"]
        if (
            call_id in self.request_ids
            or snapshot != archived["snapshot_id"]
            or original.get("original_prompt", original["prompt"]) != task.question
            or signature(original) != result["input_sha256"]
            or document["status"] != "finished"
            or request["messages"] != expected
            or archived["response_id"] != reply["id"]
            or archived["converter_usage"] != {**reply["usage"], "requests": 1}
            or "metrics" in archived
        ):
            raise ValueError("TravelPlanner archived converter error lacks its original evidence")
        try:
            parse_plan(reply)
        except json.JSONDecodeError as error:
            if archived["error_type"] != type(error).__name__:
                raise ValueError("TravelPlanner converter error changed") from error
            self.ready.append((snapshot, task, error))
            reason = str(error)
        else:
            raise ValueError("TravelPlanner archived conversion now parses")
        self.request_ids.add(call_id)
        self.proof.append({
            "source_run": str(self.run),
            "source_invocation": invocation.name,
            "task_id": task.task_id,
            "snapshot_id": snapshot,
            "converter_error": reason,
            "converter_call_id": call_id,
            "witnesses": {
                str(path.relative_to(self.run)): digest(path) for path in (*files, receipt)
            },
        })

    def extend(self, directory, recipe, calls, extension):
        additional = _GradedEpisodes(directory, recipe, previous_rows=self.native_rows)
        invocations = sorted((directory / "invocations").glob("source-*"))
        target = extension.get("incomplete_target")
        if target is not None:
            path = invocations.pop()
            if path.name != target["invocation"]:
                raise ValueError(
                    "Only the last interrupted TravelPlanner target may be retried"
                )
            self.unfinished_target = additional._validate_incomplete_target(
                path, calls.pop(path.name, ()), target
            )
        for path in invocations:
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
            episode = directory / "environment-travelplanner" / f"{path.name[7:]}.json"
            archived = _read(episode)
            if (
                target is not None and archived["status"] == "failed"
                and archived["stage"] == "converter"
            ):
                additional._retain_converter_error(path, episode, archived)
            else:
                additional.confirm_invocation(path)
        if additional.records or additional.request_ids != {
            row[0] for row in additional.auxiliary
        }:
            raise ValueError("Incomplete intermediate TravelPlanner source evidence")
        self.native_rows = additional.native_rows
        self.ready.extend(additional.ready)
        self.proof.extend(additional.proof)
        return additional.auxiliary

    def _validate_incomplete_target(self, path, states, proof):
        number = path.name.removeprefix("source-")
        episode = self.run / "environment-travelplanner" / f"{number}.json"
        result = path / "result.json"
        record = _read(episode)
        process = _read(path / "process.json")
        invocation_input = _read(path / "input.json")
        prior = _read(result)
        if (
            _read(self.run / "manifest.json")["harness"] != "openclaw"
            or digest(result) != proof["result_sha256"]
            or digest(episode) != proof["episode_sha256"]
            or not states
            or list(states) != ["success"] * (len(states) - 1) + ["invalid_response"]
            or record["status"] != "failed"
            or record["stage"] != "target"
            or record.get("request_id")
            or record["snapshot_id"] != invocation_input["snapshot_id"]
            or invocation_input.get("original_prompt", invocation_input["prompt"])
            != self.tasks[record["task_id"]].question
            or signature(invocation_input) != prior["input_sha256"]
            or prior["document"]["status"] != "error"
            or process["inference_calls"] != len(states)
            or process["returncode"]
            or process["wire_errors"]
            != [{"error_type": "TransportError", "calls": len(states)}]
        ):
            raise ValueError(
                "TravelPlanner target receipt was not interrupted before grading"
            )
        call_id = f"{path.name}-{len(states):04d}"
        ledger = self.run / "provider-chat/deepseek-debug.sqlite3"
        with closing(
            sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            error, body, reply, checksum = db.execute(
                "SELECT error,request,response,request_hash FROM calls WHERE call_id=? AND status='invalid_response'",
                (call_id,),
            ).fetchone()
        response = json.loads(reply)
        request = json.loads(body)
        if (
            sha256((_CHAT + "\0" + body).encode()).hexdigest() != checksum
            or request["model"] != response["model"]
            or request["model"] != "deepseek-flash"
        ):
            raise ValueError("Original TravelPlanner provider evidence changed")
        malformed = False
        for tool in response["choices"][0]["message"].get("tool_calls", ()):
            try:
                json.loads(tool["function"]["arguments"])
            except json.JSONDecodeError as error_:
                if f"JSONDecodeError: {error_}" == error:
                    malformed = True
        if not malformed:
            raise ValueError(
                "Expected the archived malformed TravelPlanner tool response"
            )
        tuple(settled(self.run, "chat", _CHAT, witnessed_rejection=call_id))
        return {"source_run": str(self.run), **proof, "rejected_call": call_id}


class TravelPlannerSourcePrefix(InvocationPrefix):
    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        path = run / "manifest.json"
        original = _read(path)
        editor = binding["editor_rejection"]
        if (
            digest(path) != binding["manifest_sha256"]
            or original["source"]["name"] != "travelplanner"
            or original.get("environments")
            != [{"name": "travelplanner-native-runtime"}]
            or original["algorithm"]["name"] not in ("modular_rsi", "arbor")
            or original["harness"]
            not in ("openclaw", "opencode", "miniagent", "hermes")
            or not re.fullmatch(r"worker-[0-9]{6}", editor)
        ):
            raise ValueError(
                "Expected a frozen TravelPlanner native editor interruption"
            )
        if original["algorithm"]["name"] == "arbor":
            terminal = _read(run / "invocations" / editor / "input.json")
            if (
                original["harness"] != "openclaw" or binding.get("extension")
                or not terminal["editing"] or not terminal["prompt"].startswith("[Arbor: execute]")
            ):
                raise ValueError("Expected a native Arbor execution worker")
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
            if isinstance(trajectory, ValueError):
                raise trajectory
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
                "unfinished_previous_target": self.archived.unfinished_target,
                "new_model_calls_in_replay": 0,
            },
        )
