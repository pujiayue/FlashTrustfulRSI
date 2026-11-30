"""Resume a native WorkBench source rollout after a shortened calendar tool name."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import Event

from trustrsi.deepseek_anthropic import MESSAGES_URL, validate_message
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.claude_source import ClaudeSourcePrefix, _ReplayClaudeSource, _TruncatedSourceTurn
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .workbench_source import _CALL_HINT_RUNTIME, _regrade_episode

_SHORT_NAME = "mcp__trustrsi_task__wb_15"
_DECLARED_NAME = _SHORT_NAME + "_search_events"
_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _recover_calendar_call(request, reply):
    names = {tool["name"]: tool["input_schema"] for tool in request["tools"]}
    keys = {"query", "time_min", "time_max"}
    blocks = reply["content"]
    if len(blocks) == 1:
        (block,) = blocks
        if (
            block["type"] == "tool_use" and block["name"] == _SHORT_NAME and _SHORT_NAME not in names
            and set(block["input"]) == keys and set(names.get(_DECLARED_NAME, {}).get("properties", {})) == keys
            and all(isinstance(value, str) for value in block["input"].values())
        ):
            return {**reply, "content": [{**block, "name": _DECLARED_NAME}]}
    raise ValueError("Expected only the shortened name of the declared read-only WorkBench calendar search")


class WorkBenchClaudeToolPrefix(ClaudeSourcePrefix):
    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        stage = run / "invocations/source-000001"
        environment, = old["environments"]
        if (
            set(binding) != {"directory", "manifest_sha256", "workbench_claude_tool_prefix"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("workbench", "ahe", "claude_code")
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["image"] != image or old["upstream_commit"] != upstream
            or old.get("resume_from") or old.get("invocation_prefix")
            or environment["name"] != "workbench-native-runtime" or environment["claude_transport"] != "mcp"
            or (run / "trust/selection.json").exists() or _read(run / "status.json")["status"] != "failed"
            or list((run / "invocations").iterdir()) != [stage]
            or any(old.get(key) != value for key, value in recipe.items() if key != "invocation_prefix")
        ):
            raise ValueError("Expected the sealed WorkBench Claude Code source interruption")
        self.inputs, process, result = (_read(stage / name) for name in ("input.json", "process.json", "result.json"))
        call = stage.name + "-0004"
        rows = tuple(settled(run, "messages", MESSAGES_URL, witnessed_rejection=call))
        database = run / "provider-messages/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            raw, reply, checksum, error = db.execute(
                "SELECT request,response,request_hash,error FROM calls WHERE call_id=? AND status='invalid_response'", (call,)
            ).fetchone()
        request, reply = json.loads(raw), json.loads(reply)
        validate_message(reply)
        for _, _, response, *_ in rows:
            validate_message(response)
        repaired = _recover_calendar_call(request, reply)
        if (
            self.inputs["editing"] or signature(self.inputs) != result["input_sha256"]
            or process["returncode"] or process["inference_calls"] != 4 or result["document"]["status"] != "error"
            or [row[0] for row in rows] != [f"{stage.name}-{i:04d}" for i in range(1, 4)]
            or tuple(settled(run, "chat", _CHAT))
            or error != "ValueError: Provider returned an undeclared Messages tool"
            or checksum != sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest()
        ):
            raise ValueError("The WorkBench calendar rejection differs from the sealed native invocation")

        tail = self.tail = _WorkBenchCalendarTail()
        tail.invocation = stage.name
        tail.expected = [(name, tail.canonical(body), response, request_hash) for name, body, response, _, _, request_hash in rows]
        tail.expected.append((call, tail.canonical(request), repaired, checksum))
        tail.receipt = {"original": str(run), "recovered_call": call, "request_sha256": checksum,
                        "archived_name": _SHORT_NAME, "declared_name": _DECLARED_NAME}
        tail.restored, tail.resumed, tail.ready = [], False, Event()
        self.tails = {stage.name: tail}
        self.used = False
        self.spent = settled_spend(run, 4)
        ledger = ledger_status(database.parent)
        self.usage = {"requests": 4, "input_tokens": ledger["accounted_input"], "output_tokens": ledger["accounted_output"]}

    def take(self, output, payload):
        if output.name in self.tails:
            recorded = self.inputs["environment"]
            current = payload["environment"]
            implementations = (recorded["implementation_sha256"], current["implementation_sha256"])
            # The admitted revision only added optional budget feedback. With
            # feedback off, all other inputs still have to match exactly.
            if implementations == _CALL_HINT_RUNTIME and "report_remaining_calls" not in current:
                payload = {**payload, "environment": {**current, "implementation_sha256": implementations[0]}}
                result = super().take(output, payload)
                self.tail.receipt["workbench_runtime_implementations"] = list(implementations)
                return result
        return super().take(output, payload)


class _WorkBenchCalendarTail(_ReplayClaudeSource):
    canonical = staticmethod(_TruncatedSourceTurn.canonical)


class WorkBenchClaudeAuditTail(_WorkBenchCalendarTail):
    """Continue an isolated holdout using its witnessed calendar search."""

    def __init__(self, run, role, rejection, failed_receipt):
        self.role = role
        self.invocation = role + "-000001"
        self.inputs, process, result = (
            _read(run / "invocations" / self.invocation / f) for f in ("input.json", "process.json", "result.json")
        )
        call = rejection["call_id"]
        count = process["inference_calls"]
        if (self.inputs["editing"] or signature(self.inputs) != result["input_sha256"]
                or process["returncode"] or result["document"]["status"] != "error"
                or call != f"{self.invocation}-{count:04d}"
                or _read(failed_receipt)["runtime"] != self.inputs["environment"]):
            raise ValueError("Expected the sealed failed WorkBench holdout")
        calls = [row for row in settled(run, "messages", MESSAGES_URL, witnessed_rejection=call)
                 if row[0].startswith(self.invocation + "-")]
        if [row[0] for row in calls] != [f"{self.invocation}-{i:04d}" for i in range(1, count)]:
            raise ValueError("The WorkBench holdout has missing Messages turns")
        database = run / "provider-messages/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            raw, response, checksum, error = db.execute(
                "SELECT request,response,request_hash,error FROM calls WHERE call_id=? AND status='invalid_response'",
                (call,),
            ).fetchone()
        if (checksum != sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest()
                or error not in {"ValueError: Provider returned an undeclared Messages tool",
                                 f"ValueError: Provider returned an undeclared Messages tool: {_SHORT_NAME}"}):
            raise ValueError("The rejected WorkBench calendar call changed")
        request, response = json.loads(raw), json.loads(response)
        validate_message(response)
        repaired = _recover_calendar_call(request, response)
        self.expected = [(name, self.canonical(body), reply, key) for name, body, reply, _, _, key in calls]
        self.expected.append((call, self.canonical(request), repaired, checksum))
        self.tails = {self.invocation: self}
        self.receipt = {"original": str(run), "recovered_call": call, "request_sha256": checksum,
                        "archived_name": _SHORT_NAME, "declared_name": _DECLARED_NAME,
                        "environment_failure_sha256": digest(failed_receipt)}
        self.restored, self.resumed, self.ready = [], False, Event()

    def take(self, output, payload):
        current = payload["config"]
        if (self.resumed or output.name != self.invocation
                or Path(current["source_dir"]).resolve() != (output.parents[1] / "seed").resolve()
                or {**payload, "config": {**current, "source_dir": self.inputs["config"]["source_dir"]}} != self.inputs):
            raise ValueError("The resumed WorkBench holdout changed task or snapshot")

    def verify(self, destination):
        if not self.resumed or len(self.restored) != len(self.expected):
            raise ValueError("WorkBench holdout did not consume its sealed prefix")
        write_json(destination / "continued-workbench-claude-audit.json", {**self.receipt, "reused": self.restored})


def reconcile_workbench_claude_audit(run):
    run = Path(run).resolve()
    manifest = run / "manifest.json"
    spec = _read(manifest)
    audit, = spec["audits"]
    config, = spec["environments"]
    if ((spec["source"]["name"], spec["algorithm"]["name"], spec["harness"]) != ("workbench", "ahe", "claude_code")
            or audit["benchmark"]["name"] != "workbench" or spec["model"] != "deepseek-flash"
            or spec["scope"] != "development_only" or spec["formal_data_used"] or spec["runs_formal_eval"]
            or spec.get("resume_from") or not spec.get("invocation_prefix", {}).get("workbench_claude_tool_prefix")
            or config["name"] != "workbench-native-runtime" or config["claude_transport"] != "mcp"
            or _read(run / "status.json")["status"] != "failed"):
        raise ValueError("Expected the development WorkBench Claude Code holdout interruption")
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    trust = run / "trust"
    name = audit["name"]
    (saved,) = trust.glob(name + "-*.json")
    if saved.name != name + "-initial.json":
        raise ValueError("Expected only the first independent WorkBench grade")
    snapshot = _read(trust / "selection.json")["snapshots"]["initial"]["id"]
    environment = tuple((p, _read(p)) for p in (run / "environment-workbench").glob("*.json"))
    (receipt,) = (p for p, row in environment if row.get("event", {}).get("task_id") == task.task_id)
    (failure,) = (p for p, row in environment if row.get("status") == "failed"
                  and row["task_id"] == task.task_id and row["snapshot_id"] == snapshot)
    ledger = ledger_status(run / "provider-messages")
    (rejected,) = (row for row in ledger["calls"] if row["state"] != "success")
    rejection = {"provider": "provider-messages", "call_id": rejected["call_id"], "state": "invalid_response"}
    tail = WorkBenchClaudeAuditTail(run, name + "-initial-rep2", rejection, failure)
    invocation = run / "invocations" / (saved.stem + "-000001")
    count = sum(row["call_id"].startswith(invocation.name + "-") for row in ledger["calls"])
    witnessed, _, grade, proof = _regrade_episode(
        run, spec, benchmark, task, invocation, count, environment_receipt=receipt,
    )
    (record,) = _read(saved)
    leading, *messages = record["messages"]
    if (witnessed != snapshot or tail.inputs["snapshot_id"] != snapshot
            or tail.inputs["original_prompt"] != task.question or leading.get("snapshot_id") != snapshot
            or native_adapter.trajectory_record(grade) != {**record, "messages": messages}):
        raise ValueError("WorkBench held-out grade changed after independent regrade")
    item = {"role": "initial", "repetition": 1, "snapshot_id": snapshot, "evidence": saved.name,
            "sha256": digest(saved), "reused": False,
            "witnesses": [{"file": file, "sha256": key} for file, key in proof["witnesses"].items()
                          if file != "trust/initial.json"]}
    index = {"schema": "trustrsi.reconciled-executions.v1", "reconciler": "workbench-claude-calendar",
             "source": str(run), "manifest_sha256": digest(manifest),
             "audits": {name: {"task_ids": [task.task_id], "executions": [item]}},
             "discarded": rejection, "model_calls": 0}
    return index, tail
