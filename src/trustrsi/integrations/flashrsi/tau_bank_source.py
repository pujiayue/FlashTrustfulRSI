"""Resume native Banking evolution from fully witnessed source episodes."""

from collections import deque
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import re
import sqlite3

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .tau_receipts import snapshot_turn, verify_rejected_snapshot_turn

_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


class BankingSourcePrefix:
    def __init__(self, binding, recipe, image, upstream):
        self.source = source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        old = _read(manifest)
        _require(
            digest(manifest) == binding["manifest_sha256"]
            and old["image"] == image
            and old["upstream_commit"] == upstream
            and old["model"] == "deepseek-flash"
            and old["runs_formal_eval"] is False
            and old["source"]["name"] == "tau3_banking"
            and old["worker"]["type"] == "llm"
            and (old["algorithm"]["name"], old["harness"])
            in {("ace", "openclaw"), ("opro", "opencode"), ("gepa", "pi")}
            and not old.get("invocation_prefix")
            and not (source / "trust/selection.json").exists()
            and _read(source / "status.json")["status"] == "failed",
            "Expected Banking source evolution interrupted before native selection",
        )
        for key, value in recipe.items():
            if key != "invocation_prefix":
                _require(old.get(key) == value, f"Banking continuation changed {key}")
        env = source / "environment-tau3-banking"
        receipts = sorted(env.glob("*.json"))
        *complete, interrupted = receipts
        failure = _read(interrupted)
        _require(
            complete
            and [p.name for p in receipts]
            == [f"{i:06d}.json" for i in range(1, len(receipts) + 1)]
            and failure["status"] == "failed"
            and failure["native_error"] == "Tau Target turn failed (RuntimeError)"
            and not failure["timeout"]
            and not failure["child_exit"],
            "Expected complete Banking episodes followed by one native target rejection",
        )
        rejected = self._rejection(failure)
        self.episodes = deque()
        self.proof = self._recover_episodes(old, complete, rejected, failure)
        (identifier, state) = rejected[:2]
        ledgers = [
            ledger_status(source / f"provider-{role}")
            for role in ("chat", "judge", "simulator")
        ]
        self.usage = {
            "requests": sum(len(ledger["calls"]) for ledger in ledgers),
            "input_tokens": sum(ledger["accounted_input"] for ledger in ledgers),
            "output_tokens": sum(ledger["accounted_output"] for ledger in ledgers),
        }
        self.spent = settled_spend(source, self.usage["requests"])
        self.rejected = {
            "call_id": identifier,
            "state": state,
            "episode_sha256": digest(interrupted),
        }
        self.used = []

    def _rejection(self, failure):
        path = self.source / "provider-chat/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            (receipt,) = db.execute(
                "SELECT call_id,status,error,request,response,request_hash FROM calls WHERE status!='success'"
            ).fetchall()
        call = receipt[0]
        match = re.fullmatch(r"(source-[0-9]{6})-([0-9]{4})", call)
        _require(
            match, "The rejected Banking request does not belong to source evolution"
        )
        invocation, number = match[1], int(match[2])
        _, process, document = snapshot_turn(
            self.source,
            invocation,
            failure["snapshot_id"],
            expected_errors=({"error_type": "TransportError", "calls": number},),
        )
        last = max(p.name for p in (self.source / "invocations").glob("source-*"))
        _require(
            invocation == last, "The original source continued after the rejection"
        )
        verify_rejected_snapshot_turn(receipt, process, document, number)
        return receipt

    def _recover_episodes(self, old, receipt_paths, rejected, failure):
        source = self.source
        requests = tuple(
            settled(source, "chat", _CHAT, witnessed_rejection=rejected[0])
        )
        self.worker_rows = {
            call: (request, reply)
            for call, request, reply, *_ in requests
            if call.startswith("text-worker-")
        }
        self.worker_calls = frozenset(self.worker_rows)
        target = {call for call, *_ in requests if call.startswith("source-")}
        _require(
            len(requests) == len(target) + len(self.worker_rows),
            "Unexpected Banking role requests",
        )
        roles = {
            role: tuple(settled(source, role, _CHAT)) for role in ("simulator", "judge")
        }
        native = source / "trust/native/trajectories"
        entries = [
            (path, row)
            for path in sorted(native.glob("*.json"))
            for row in _read(path).get("trajectories", ())
        ]
        _require(
            len(entries) == len(receipt_paths),
            "Some Banking episodes lack a native scored trajectory",
        )
        raw_workers = [path for path in sorted(native.glob("*-worker.json"))]
        _require(
            len(raw_workers) == len(self.worker_rows),
            "Some native Banking worker replies are missing",
        )
        for (request, response), path in zip(
            self.worker_rows.values(), raw_workers, strict=True
        ):
            raw = _read(path)
            _require(
                request["messages"][-1]["content"] == raw["prompt"]
                and response["choices"][0]["message"]["content"]
                == raw["trajectory"]["output"],
                "Native worker output differs from its sealed official reply",
            )
        splits = create_benchmark(old["source"]).load()
        tasks = {
            task.task_id: task for split in ("train", "dev") for task in splits[split]
        }
        proof = []
        turn_number = 0
        all_episodes = [_read(path) for path in receipt_paths] + [failure]
        for role, records in roles.items():
            expected = {
                f"tau2-{seq}-{role}-{index}"
                for seq, record in enumerate(all_episodes, 1)
                for index in range(1, record["role_calls"].get(role, 0) + 1)
            }
            _require(
                {row[0] for row in records} == expected,
                f"Banking {role} ledger differs",
            )
        for path, (trajectory_path, row), episode in zip(
            receipt_paths, entries, all_episodes[:-1], strict=True
        ):
            witness = [path, trajectory_path]
            event = row["messages"][-1]
            task = tasks[episode["task_id"]]
            _require(
                episode["status"] == "completed"
                and not episode["timeout"]
                and not episode["child_exit"]
                and not episode["inference_failures"]
                and row["status"] == "finished"
                and event["type"] == "Tau2Simulator"
                and all(episode.get(key) == value for key, value in event.items())
                and event["task_checksum"] == task.metadata["task_checksum"]
                and event["task_id"] == task.task_id == row["task"]["task_id"]
                and event["reward"] == row["metrics"]["reward"],
                "Sealed Banking episode does not match the native score",
            )
            turns = [
                message["trajectory"]
                for message in row["messages"]
                if message["type"] == "Tau2AgentExecution"
            ]
            _require(turns, "Missing target turns in the scored Banking trajectory")
            for turn in turns:
                turn_number += 1
                name = f"source-{turn_number:06d}"
                files, process, document = snapshot_turn(
                    source, name, event["snapshot_id"]
                )
                _require(
                    turn["status"] == document["status"] == "finished"
                    and turn["messages"][0]["snapshot_id"] == event["snapshot_id"]
                    and turn["messages"][1:] == document["messages"]
                    and all(
                        turn[key] == document[key]
                        for key in ("task", "output", "metrics")
                    ),
                    "Saved Banking target turn differs from its native result",
                )
                for i in range(1, process["inference_calls"] + 1):
                    target.remove(f"{name}-{i:04d}")
                witness.extend(files)
            trajectory = native_adapter.records.decode(
                {key: value for key, value in row.items() if key != "task"},
                task=task,
            )
            self.episodes.append((event["snapshot_id"], task, trajectory))
            proof.append(
                {
                    "task_id": task.task_id,
                    "snapshot_id": event["snapshot_id"],
                    "native_reward": event["reward"],
                    "target_turns": len(turns),
                    "witnesses": {
                        str(path.relative_to(source)): digest(path) for path in witness
                    },
                }
            )
        _require(
            all(int(call.split("-")[1]) > turn_number for call in target),
            "Unmatched successful request inside a retained Banking episode",
        )
        return proof

    def remaining_budget(self, budget):
        return replace(
            budget,
            **{key: getattr(budget, key) - value for key, value in self.usage.items()},
        )

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_rows, self.worker_calls)

    def bind(self, runtime):
        async def run(agent, task):
            if not self.episodes:
                return await runtime(agent, task)
            snapshot, expected, trajectory = self.episodes.popleft()
            _require(
                agent.snapshot.id == snapshot and task == expected,
                "Native Banking execution diverged before the last sealed episode",
            )
            self.used.append(task.task_id)
            return trajectory

        return run

    def verify_history(self, directory):
        _require(
            not self.episodes and not self.worker_rows,
            "Unused sealed Banking episodes or worker replies",
        )
        write_json(
            directory / "continued-prefix.json",
            {
                "source": str(self.source),
                "retained_task_ids": self.used,
                "episodes": self.proof,
                "replaced_failure": self.rejected,
                "retained_worker_requests": len(self.worker_calls),
                "new_model_calls_in_replay": 0,
            },
        )
