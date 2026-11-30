"""Reuse AppWorld's completed source grades before resuming Arbor's Pi rollout."""

from collections import deque
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import re
import sqlite3

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .appworld_receipts import _CHAT, _read, _require, _witnessed_episode
from .balance_source import ChatBalanceTail


def _normalize_pi_request(request):
    messages = list(request["messages"])
    system = messages[0]
    text, references = re.subn(
        r"/tmp/checkout-[a-z0-9_]{8}(?=/runtime/pi_native/reference|/AGENTS\.md)",
        "<checkout>",
        system["content"],
    )
    text, work_path = re.subn(r"(?m)^/tmp/flashrsi-pi-[a-z0-9_]{8}/work$", "<work>", text)
    _require(system["role"] == "system" and references == 4 and work_path == 1,
             "Unexpected Pi system checkout and working-directory references")
    messages[0] = {**system, "content": text}
    return {**request, "messages": messages}


class _AppWorldPiBalanceTail(ChatBalanceTail):
    invocation = "source-000001"
    normalize = staticmethod(_normalize_pi_request)

    def __init__(self, source, previous, rows, rejection, per_call_output):
        self.source = source
        self.per_call_output = per_call_output
        self.position = 0
        folder = source / "invocations" / previous
        files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
        self.inputs, process, result = map(_read, files)
        self.rejected = previous + f"-{len(rows) + 1:04d}"
        _require(
            signature(self.inputs) == result["input_sha256"] and process["returncode"] == 0
            and result["document"]["status"] == "error" and process["inference_calls"] == len(rows) + 1
            and process["wire_errors"] == [{"error_type": "RuntimeError", "calls": 14},
                                            {"error_type": "TransportError", "calls": len(rows) + 1}]
            and [row[0] for row in rows] == [f"{previous}-{i:04d}" for i in range(1, len(rows) + 1)],
            "Expected the archived Pi AppWorld transcript and its first unsettled action",
        )
        self.replies = [(name, self.normalize(request), response, checksum)
                        for name, request, response, _, _, checksum in rows]
        database = source / "provider-chat/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            (request,) = db.execute("SELECT request FROM calls WHERE call_id=?", (self.rejected,)).fetchone()
        self.replies.append((self.rejected, self.normalize(json.loads(request)), None, rejection["request_sha256"]))
        self.proof = {
            "original_call_id": self.rejected, "request_sha256": rejection["request_sha256"],
            "native_files": {str(path.relative_to(source)): digest(path) for path in files},
        }


class AppWorldArborBalancePrefix:
    """Regrade the two original training episodes and resume the development episode."""

    replay_worker_invocations = False

    def __init__(self, binding, recipe, image, upstream):
        run = self.source = Path(binding["directory"]).resolve()
        path = run / "manifest.json"
        old = _read(path)
        _require(
            set(binding) == {"directory", "manifest_sha256", "appworld_arbor_balance_prefix"}
            and digest(path) == binding["manifest_sha256"]
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"]) == ("appworld", "arbor", "pi")
            and old["scope"] == "development_only" and not old["formal_data_used"] and not old["runs_formal_eval"]
            and old["image"] == image and old["upstream_commit"] == upstream and old["model"] == "deepseek-flash"
            and not any(old.get(key) for key in ("first_source_call", "resume_from", "invocation_prefix", "frozen"))
            and _read(run / "status.json")["status"] == "failed" and not (run / "trust/selection.json").exists()
            and all(old.get(key) == value for key, value in recipe.items() if key != "invocation_prefix"),
            "Expected an unchanged AppWorld Arbor × Pi continuation recipe",
        )
        self.events = _read(run / "trust/events.json")
        _require([(event["kind"], event["native_sequence"]) for event in self.events] == [("baseline-train", 1)],
                 "The AppWorld balance stop must follow the original training baseline")
        database = run / "provider-chat/deepseek-debug.sqlite3"
        rejected = "source-000003-0017"
        receipt = verified_http_interruption(database, rejected, _CHAT)
        _require(receipt["http_status"] == 402, "Expected the settled AppWorld balance interruption")
        requests = tuple(settled(run, "chat", _CHAT, witnessed_rejection=rejected, rejected_state="http_error"))
        roles = {name.rsplit("-", 1)[0] for name, *_ in requests}
        _require(roles == {"source-000001", "source-000002", "source-000003"},
                 "Unexpected work in the sealed AppWorld source ledger")
        ledger = ledger_status(database.parent)
        self.usage = {"requests": len(ledger["calls"]), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(run, self.usage["requests"])
        self.pending = deque()
        self.proof = []
        benchmark = create_benchmark(old["source"])
        splits = benchmark.load()
        trace = run / "trust/native/trajectories/00001-baseline-train.json"
        rows = _read(trace)
        initial = native_adapter.snapshots.load_verified(run / "trust/initial.json", snapshot_id=rows["snapshot_id"])
        self.snapshot = initial.id
        count = old["target"]["max_turns"]
        for index, (task, row) in enumerate(zip(splits["train"], rows["trajectories"], strict=True), 1):
            name = f"source-{index:06d}"
            archived = [entry for entry in requests if entry[0].startswith(name + "-")]
            _require([entry[0] for entry in archived] == [f"{name}-{i:04d}" for i in range(1, len(archived) + 1)],
                     "AppWorld training requests differ from the original native episode")
            rollout, files = _witnessed_episode(benchmark, task, row, run / "invocations" / name,
                                                 self.snapshot, count, len(archived))
            self.pending.append((task, rollout))
            self.proof.append({"task_id": task.task_id, "calls": len(archived), "scores": dict(rollout.metrics),
                               "files": {str(path.relative_to(run)): digest(path) for path in (*files, trace)}})
        _require(len(self.pending) == 2, "Expected exactly two graded AppWorld training episodes")
        unfinished = [row for row in requests if row[0].startswith("source-000003-")]
        _require(len(unfinished) == 16, "The partial AppWorld episode has missing provider turns")
        self.partial_target = _AppWorldPiBalanceTail(run, "source-000003", unfinished, receipt,
                                                       old["budget"]["per_call_output"])
        (self.development_task,) = splits["dev"]
        inputs = self.partial_target.inputs
        _require(inputs["snapshot_id"] == self.snapshot and inputs["environment"] == {"task_id": self.development_task.task_id}
                 and inputs["original_prompt"] == self.development_task.question,
                 "AppWorld replay changed the interrupted development task")

    def remaining_budget(self, budget):
        return replace(budget, **{name: getattr(budget, name) - used for name, used in self.usage.items()})

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if self.pending:
                expected, logged = self.pending.popleft()
                _require(task == expected and agent.snapshot.id == self.snapshot, "The AppWorld training order changed")
                return logged
            if not self.partial_target.used:
                _require(task == self.development_task and agent.snapshot.id == self.snapshot,
                         "The AppWorld development episode must resume before new work")
            return await runtime(agent, task)

        return run

    def verify_history(self, trust):
        _require(not self.pending and self.partial_target.used
                 and _read(trust / "events.json")[:len(self.events)] == self.events,
                 "The native AppWorld history did not consume its verified source prefix")
        write_json(trust / "continued-appworld-402.json", {
            "source": str(self.source), "source_episodes": self.proof, "interruption": self.partial_target.proof,
        })
