"""Continue a public-web holdout after a rejected Claude Code Messages turn."""

import asyncio
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import Event
from types import SimpleNamespace

from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.claude_source import _ReplayClaudeSource, _TruncatedSourceTurn
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL, validate_message
from trustrsi.protocols.frozen import execution_plan
from trustrsi.provider import write_json

from . import create_benchmark, native_adapter
from .library_source import read, require
from .runtime import execution_role_slug
from .runtime.public_search import PublicSearchTools
from .web_research import archived_public_tools
from .web_research_receipts import replay_judge, verify_web_episode


_CHAT = "https://api.deepseek.com/chat/completions"
_MCP = "mcp__trustrsi_task__"


def _tool_observations(turns, boundary):
    """Read only task-local observations from the matching SDK tool results."""
    operations, urls = [], set()
    for (_, request, reply, *_), following in zip(
        turns, [row[1] for row in turns[1:]] + [boundary], strict=True
    ):
        validate_message(reply)
        answer, observed = following["messages"][-2:]
        require(answer["role"] == "assistant" and observed["role"] == "user",
                "Expected the next native tool observation")
        calls = [b for b in reply["content"] if b["type"] == "tool_use"]
        require(calls and [b for b in answer["content"] if b["type"] == "tool_use"] == calls,
                "Archived tool invocation differs from its official reply")
        declared = {tool["name"] for tool in request["tools"]}
        for call in calls:
            name = call["name"]
            require(name in declared, "Archived prefix contains an undeclared tool")
            result, = (b for b in observed["content"]
                       if b.get("type") == "tool_result" and b.get("tool_use_id") == call["id"])
            if name == "Skill":
                continue  # Claude Code reads the same frozen skill during exact request replay.
            tool = name.removeprefix(_MCP)
            require(name.startswith(_MCP) and tool in PublicSearchTools.schemas,
                    "Unsupported tool in the archived web prefix")
            block, = result["content"]
            require(block["type"] == "text", "Expected a recorded public retrieval result")
            value, args = json.loads(block["text"]), call["input"]
            require(isinstance(value, dict), "Public tool reply must be an object")
            if tool == "public_search":
                require(set(args) == {"query"} and isinstance(args["query"], str),
                        "Invalid archived public search input")
                urls.update(hit["url"] for hit in value.get("matches", ()))
            else:
                require(set(args) == {"url"} and isinstance(args["url"], str)
                        and (args["url"] in urls or value == {"error": "ValueError"}),
                        "Archived result has no matching public search URL")
            operations.append(({"name": tool, "arguments": args}, value))
    require(operations and any(result.get("matches") for _, result in operations),
            "Missing successful archived public search")
    return operations


class WebClaudeAuditTail(_ReplayClaudeSource):
    """Replay matched Messages turns and retry only the rejected inference."""

    canonical = staticmethod(_TruncatedSourceTurn.canonical)

    def __init__(self, run, role, inputs, turns, boundary, rejection):
        self.role = role
        self.invocation = execution_role_slug(role) + "-000001"
        self.inputs = inputs
        self.expected = [(name, self.canonical(request), reply, checksum)
                         for name, request, reply, _, _, checksum in turns]
        self.boundary = self.canonical(boundary)
        self.operations = deque(_tool_observations(turns, boundary))
        self.observed = 0
        self.restored, self.resumed, self.ready = [], False, Event()
        self.receipt = {"source": str(run), "rejected_request": rejection["call_id"],
                        "request_sha256": rejection["request_sha256"]}

    @property
    def tails(self):
        return {self.invocation: self}

    def take(self, output, payload):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        require(output.name == self.invocation and {**payload, "config": config} == self.inputs,
                "Claude Code audit task, snapshot or runtime changed")

    def bind_environment(self, runtime):
        async def execute(agent, task):
            tools = PublicSearchTools(task)
            require(not self.resumed and tools.identity == self.inputs["environment"]
                    and agent.snapshot.id == self.inputs["snapshot_id"]
                    and task.question == self.inputs["original_prompt"],
                    "Claude Code audit environment changed")
            live_call = tools.call

            def call(body):
                if not self.operations:
                    require(self.resumed, "Unexpected tool before the missing Messages turn")
                    return live_call(body)
                expected, result = self.operations[0]
                require(body == expected, "Public tool input differs from the archived call")
                self.operations.popleft()
                self.observed += 1
                if body["name"] == "public_search":
                    tools.urls.update(hit["url"] for hit in result.get("matches", ()))
                tools.records.append({"tool": body["name"], "arguments": body["arguments"], "result": result})
                return result

            tools.call = call
            token = archived_public_tools.set(lambda _: tools)
            try:
                return await runtime(agent, task)
            finally:
                archived_public_tools.reset(token)
        return execute

    def transport(self, provider, output):
        def continue_turn(protocol, body, request_id=None):
            if not self.resumed:
                require(protocol == "anthropic" and self.canonical(body) == self.boundary
                        and not self.operations, "Claude Code audit changed at the rejected Messages turn")
                *history, last = body["messages"]
                note = {"type": "text", "text": (
                    "Use the public observations already returned. Reply in the format requested by the task. "
                    "If more retrieval is needed, use only the tools declared for this request."
                )}
                body = {**body, "messages": [*history, {**last, "content": [*last["content"], note]}]}
                write_json(output / "continued-web-turn.json",
                           {**self.receipt, "reused": self.restored, "public_observations": self.observed})
            return provider.invoke(protocol, body, request_id=request_id)

        return super().transport(SimpleNamespace(budget=provider.budget, db=provider.db, invoke=continue_turn), output)

    def verify(self, destination):
        require(self.resumed and not self.operations and len(self.restored) == len(self.expected),
                "Claude Code audit did not use its complete sealed prefix")
        write_json(destination / "continued-web-claude-audit.json",
                   {**self.receipt, "reused": self.restored, "public_observations": self.observed})


def _rejected_turn(run):
    database = run / "provider-messages/deepseek-debug.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        rejected, = db.execute("SELECT call_id,status,request,response,request_hash,error FROM calls "
                               "WHERE status!='success'").fetchall()
    call, state, raw, raw_response, checksum, error = rejected
    request, response = json.loads(raw), json.loads(raw_response)
    validate_message(response)
    declared = {tool["name"] for tool in request["tools"]}
    bad = {block["name"] for block in response["content"] if block["type"] == "tool_use"} - declared
    require(state == "invalid_response" and request["model"] == "deepseek-flash"
            and sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest() == checksum
            and response["stop_reason"] == "tool_use" and bool(bad)
            and error in {f"ValueError: Provider returned an undeclared Messages tool: {name}" for name in bad},
            "Expected the witnessed undeclared Messages tool rejection")
    return {"provider": "provider-messages", "call_id": call, "state": state,
            "request_sha256": checksum}, request


def reconcile_web_claude_audit(run):
    """Regrade completed web arms with archived judges and verify the interrupted arm."""
    run = Path(run).resolve()
    manifest = read(run / "manifest.json")
    (audit,) = manifest["audits"]
    (environment,) = manifest["environments"]
    source_name = manifest["source"]["name"]
    require(manifest["scope"] == "development_only" and manifest["formal_data_used"] is False
            and manifest["runs_formal_eval"] is False and manifest["model"] == "deepseek-flash"
            and manifest["harness"] == "claude_code" and not manifest.get("resume_from")
            and source_name == audit["benchmark"]["name"] == "deepsearchqa"
            and environment["name"] == "web-research-native" and read(run / "status.json")["status"] == "failed",
            "Expected a sealed Claude Code public-web development audit")
    benchmark = create_benchmark(audit["benchmark"])
    (task,) = benchmark.load()["test"]
    name = audit["name"]
    require(manifest["input_membership"][name] == [task.task_id]
            and all(task.task_id not in ids for ids in manifest["input_membership"]["source"].values()),
            "Public web holdout membership changed")
    trust = run / "trust"
    snapshots = read(trust / "selection.json")["snapshots"]
    checkpoints = {int(k[11:]): v for k, v in snapshots.items() if k.startswith("checkpoint-")}
    schedule = AuditSchedule(**manifest["audit_schedule"])
    planned = [(role, rep, snap["id"], f"{name}-{role}" + (f"-rep{rep}" if rep > 1 else ""))
               for role, count, snap in execution_plan(schedule, snapshots["initial"], snapshots["selected"], checkpoints)
               for rep in range(1, count + 1)]
    rejection, boundary = _rejected_turn(run)
    invocation, turn = rejection["call_id"].rsplit("-", 1)
    stopped, = (i for i, (_, _, _, role) in enumerate(planned)
                if invocation == execution_role_slug(role) + "-000001")
    _, _, snapshot, pending_role = planned[stopped]
    pending = run / "invocations" / invocation
    input_path, process_path, result_path = (pending / n for n in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(read, (input_path, process_path, result_path))
    count = process["inference_calls"]
    tools = PublicSearchTools(task)
    require(count > 1 and turn == f"{count:04d}" and process["returncode"] == 0
            and result["document"]["status"] == "error" and signature(inputs) == result["input_sha256"]
            and inputs["original_prompt"] == task.question and inputs["environment"] == tools.identity
            and inputs["snapshot_id"] == snapshot and inputs["task_tool_schemas"] == tools.schemas
            and inputs["editing"] is False, "Audit stopped outside the witnessed task and snapshot")
    rows = list(settled(run, "messages", MESSAGES_URL, witnessed_rejection=rejection["call_id"]))
    calls = Counter(row[0].rsplit("-", 1)[0] for row in rows)
    prefix = [row for row in rows if row[0].startswith(invocation + "-")]
    require([row[0] for row in prefix] == [f"{invocation}-{i:04d}" for i in range(1, count)],
            "Missing or reordered successful Messages turns")
    tail = WebClaudeAuditTail(run, pending_role, inputs, prefix, boundary, rejection)
    preceding = planned[:stopped]
    require(bool(preceding) and {p.name for p in trust.glob(f"{name}-*.json")} ==
            {stem + ".json" for _, _, _, stem in preceding}, "Incomplete or unexpected completed audit arms")
    source_count = sum(k.startswith("source-") for k in calls)
    expected_actors = {execution_role_slug(stem) + "-000001" for _, _, _, stem in preceding}
    require({k for k in calls if not k.startswith("source-")} == expected_actors | {invocation},
            "Unmatched paid audit actors")
    judges = {row[0]: row for row in settled(run, "judge", _CHAT)}
    sequence = [f"{source_name}-{i}-judge-1" for i in range(1, source_count + len(preceding) + 1)]
    require(set(judges) == set(sequence), "Missing or unmatched independent web judges")
    judge, remaining = replay_judge([judges[key] for key in sequence[source_count:]],
                                    manifest["budget"]["per_call_output"])
    entries = []

    async def regrade():
        for i, (role, rep, snapshot_id, stem) in enumerate(preceding, source_count + 1):
            saved = trust / (stem + ".json")
            (row,) = read(saved)
            actor = run / "invocations" / (execution_role_slug(stem) + "-000001")
            require(row["task"] == native_adapter.records.task_record(task), "Archived audit task changed")
            (checked, _, _), proof = await verify_web_episode(
                run, benchmark, {task.task_id: task}, judge, i, actor, (saved, row),
                calls[actor.name], miniagent=False,
            )
            require(checked == snapshot_id, "Independent web audit snapshot changed")
            entries.append({"role": role, "repetition": rep, "snapshot_id": snapshot_id,
                            "evidence": saved.name, "sha256": digest(saved), "reused": False,
                            "witnesses": [{"file": f, "sha256": sha}
                                          for f, sha in proof["witnesses"].items() if f.startswith("invocations/")]})

    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(lambda: asyncio.run(regrade())).result()
    require(not remaining,
            "An independent holdout judge reply was not consumed")
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "web-claude-declared-tools",
        "source": str(run), "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
        "discarded": {k: v for k, v in rejection.items() if k != "request_sha256"},
        "audits": {name: {"task_ids": [task.task_id], "source_split_checked": True, "executions": entries}},
        "pending": {str(p.relative_to(run)): digest(p) for p in (input_path, process_path, result_path)},
        "prefix_requests": {row[0]: row[-1] for row in prefix},
    }, tail
