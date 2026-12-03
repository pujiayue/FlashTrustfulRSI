"""Resume an independently judged DeepSearchQA audit from sealed public observations."""

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shlex
import sqlite3

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .balance_source import _ENDPOINT, _read
from .runtime.public_search import PublicSearchTools
from .web_research import archived_public_tools
from .web_research_receipts import replay_judge, verify_web_episode


_BRIDGE = "python /workspace/environment/tool.py"


def _checked_public_observations(replies, terminal, *, shell_name, decode_output):
    visits = []
    seen_urls = set()
    for row, following in zip(replies, [r[1] for r in replies[1:]] + [terminal], strict=True):
        choice, = row[2]["choices"]
        tool, = choice["message"]["tool_calls"]
        command = json.loads(tool["function"]["arguments"])
        if (choice["finish_reason"] != "tool_calls" or tool["function"]["name"] != shell_name
                or set(command) != {"command"}):
            raise ValueError("Expected a recorded task-local public tool command")
        command = command["command"]
        if command in (f"{_BRIDGE} --list", f"{_BRIDGE} --describe public_search; {_BRIDGE} --describe read_result"):
            continue
        tokens = shlex.split(command)
        if (len(tokens) != 4 or tokens[:2] != ["python", "/workspace/environment/tool.py"]
                or command != shlex.join(tokens) or tokens[2] not in PublicSearchTools.schemas):
            raise ValueError("Cannot replay an undeclared public retrieval command")
        name, args = tokens[2], json.loads(tokens[3])
        observation, = (m for m in following["messages"] if m.get("tool_call_id") == tool["id"])
        if observation["role"] != "tool":
            raise ValueError("Expected the original public tool observation")
        result = decode_output(observation["content"])
        if name == "public_search":
            if set(args) != {"query"} or not isinstance(args["query"], str):
                raise ValueError("Invalid archived public search request")
            seen_urls.update(hit["url"] for hit in result["matches"])
        elif (set(args) != {"url"} or not isinstance(args["url"], str)
              or (args["url"] not in seen_urls and result != {"error": "ValueError"})):
            raise ValueError("Archived read lacks a returned search URL or its original rejection")
        visits.append({"tool": name, "arguments": args, "result": result})
    return visits


def _sealed_operations(replies, terminal):
    visits = _checked_public_observations(replies,terminal,shell_name="exec",decode_output=json.loads)
    if [v["tool"] for v in visits] != ["public_search", "public_search", "read_result"]:
        raise ValueError("Unexpected set of archived DeepSearchQA retrievals")
    return visits


class PublicChatAuditTail:
    """Reuse a complete set of paid replies and public observations before answering."""

    def __init__(self, role, invocation, inputs, replies, interruption, terminal, *, operations,
                 benchmark, normalize_request=None, retry_rate_limit=False):
        if retry_rate_limit and (interruption.get("http_status"), interruption.get("error_type")) != (429, "rate_limit_error"):
            raise ValueError("An exact public research retry requires a settled rate-limit rejection")
        self.role, self.invocation, self.inputs = role, invocation, inputs
        self.replies, self.interruption, self.terminal = deque(replies), interruption, terminal
        self.operations = deque(operations)
        self.benchmark = benchmark
        self.normalize_request = normalize_request
        self.replayed = []
        self.observed = 0
        self.finished = False
        self.retry_rate_limit = retry_rate_limit
        self.next_call = None

    @property
    def used(self):
        return self.finished and not self.replies and not self.operations

    def bind_environment(self, runtime):
        async def run(agent, task):
            if agent.snapshot.id != self.inputs["snapshot_id"] or task.question != self.inputs["original_prompt"]:
                raise ValueError("The resumed public research task or snapshot changed")
            token = archived_public_tools.set(self._tools)
            try:
                return await runtime(agent, task)
            finally:
                archived_public_tools.reset(token)
        return run

    def _tools(self, task):
        tools = PublicSearchTools(task)
        if tools.identity != self.inputs["environment"]:
            raise ValueError("Archived public research environment changed")

        live = tools.call

        def read(body):
            if not self.operations:
                if self.retry_rate_limit and self.finished:
                    return live(body)
                raise ValueError("No new retrieval is allowed for this interrupted answer")
            item = self.operations[0]
            if body != {"name": item["tool"], "arguments": item["arguments"]}:
                raise ValueError("Public tool request differs from the sealed observation")
            tools.records.append(self.operations.popleft())
            if self.retry_rate_limit and item["tool"] == "public_search":
                tools.urls.update(hit["url"] for hit in item["result"]["matches"])
            self.observed += 1
            return item["result"]

        tools.call = read
        return tools

    def bind(self, output, payload, invoke):
        rebased = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if {**payload, "config": rebased} != self.inputs:
            raise ValueError("Public research continuation changed its frozen input")

        def relay(protocol, body, request_id=None):
            original = {"thinking": {"type": "disabled"}, "stream": False, **body}
            current = self.normalize_request(original) if self.normalize_request else original
            if protocol != "chat":
                raise ValueError("Unexpected inference after the public research interruption")
            if self.finished:
                if not self.retry_rate_limit or request_id != f"{self.invocation}-{self.next_call:04d}":
                    raise ValueError("Unexpected inference after the public research interruption")
                self.next_call += 1
                return invoke(protocol, body, request_id=request_id)
            if self.replies:
                name, request, answer, _, _, checksum = self.replies[0]
                expected = self.normalize_request(request) if self.normalize_request else request
                if request_id != name or current != expected:
                    raise ValueError("Native public research request differs from its sealed reply")
                self.replies.popleft()
                witness = {"call_id": name, "request_sha256": checksum}
                if self.normalize_request:
                    witness["normalized_request_sha256"] = signature(current)
                self.replayed.append(witness)
                return answer
            terminal = self.normalize_request(self.terminal) if self.normalize_request else self.terminal
            if request_id != self.interruption["call_id"] or current != terminal or self.operations:
                raise ValueError("The first missing public research request changed")
            if self.retry_rate_limit:
                self.next_call = int(request_id.rsplit("-", 1)[1]) + 1
                self.finished = True
                return invoke(protocol, body, request_id=request_id)
            note = {"role": "user", "content":
                    "Use the public evidence already retrieved and return the requested final answer. Do not call more tools."}
            result = invoke(protocol, {**body, "messages": [*body["messages"], note], "tool_choice": "none"},
                            request_id=request_id)
            self.finished = True
            return result

        return relay

    def verify(self, destination):
        if not self.used:
            raise ValueError("The public research audit did not complete its witnessed interruption")
        write_json(destination / f"continued-{self.benchmark}-audit.json", {
            "role": self.role, "reused_requests": self.replayed,
            "reused_public_observations": self.observed, "original_rejection": self.interruption,
        })


class DeepSearchAuditTail(PublicChatAuditTail):
    def __init__(self, role, invocation, inputs, replies, interruption, terminal):
        super().__init__(role,invocation,inputs,replies,interruption,terminal,
                         operations=_sealed_operations(replies,terminal),benchmark="deepsearchqa")


def reconcile_deepsearch_audit(source):
    source = Path(source).resolve()
    manifest = _read(source / "manifest.json")
    audit, = manifest["audits"]
    env, = manifest["environments"]
    if (
        manifest["scope"] != "development_only" or manifest["formal_data_used"] or manifest["runs_formal_eval"]
        or manifest["model"] != "deepseek-flash" or manifest.get("resume_from")
        or (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        != ("deepsearchqa", "evo_harness", "openclaw")
        or audit["benchmark"]["name"] != "deepsearchqa" or env["name"] != "web-research-native"
        or _read(source / "status.json")["status"] != "failed"
    ):
        raise ValueError("Expected the sealed DeepSearchQA OpenClaw development interruption")
    name = audit["name"]
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    if (manifest["input_membership"][name] != [task.task_id]
            or task.task_id in {k for group in manifest["input_membership"]["source"].values() for k in group}):
        raise ValueError("DeepSearchQA heldout task changed")
    role = f"{name}-initial-rep2"
    pending = source / "invocations" / f"{role}-000001"
    call = pending.name + "-0006"
    database = source / "provider-chat/deepseek-debug.sqlite3"
    interruption = {"call_id": call, **verified_http_interruption(database, call, _ENDPOINT)}
    inputs, process, result = (_read(pending / n) for n in ("input.json", "process.json", "result.json"))
    trust = source / "trust"
    snapshot = _read(trust / "selection.json")["snapshots"]["initial"]["id"]
    if (
        interruption["http_status"] != 402 or inputs["snapshot_id"] != snapshot
        or inputs["original_prompt"] != task.question or signature(inputs) != result["input_sha256"]
        or result["document"]["status"] != "error"
        or process["returncode"] or process["inference_calls"] != 6
        or process["wire_errors"] != [{"error_type": "TransportError", "calls": 6}]
    ):
        raise ValueError("DeepSearchQA did not stop at the original provider response")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        raw, = connection.execute("SELECT request FROM calls WHERE call_id=?", (call,)).fetchone()
    if sha256((_ENDPOINT + "\0" + raw).encode()).hexdigest() != interruption["request_sha256"]:
        raise ValueError("DeepSearchQA interrupted provider request changed")
    replies = list(settled(source, "chat", _ENDPOINT, witnessed_rejection=call, rejected_state="http_error"))
    partial = [row for row in replies if row[0].startswith(pending.name + "-")]
    if [row[0] for row in partial] != [f"{pending.name}-{i:04d}" for i in range(1, 6)]:
        raise ValueError("Missing original paid DeepSearchQA turns")
    tail = DeepSearchAuditTail(role, pending.name, inputs, partial, interruption, json.loads(raw))
    saved = trust / f"{name}-initial.json"
    if set(trust.glob(f"{name}-*.json")) != {saved}:
        raise ValueError("Unexpected complete DeepSearchQA audit arms")
    row, = _read(saved)
    if row["task"] != native_adapter.records.task_record(task):
        raise ValueError("Archived DeepSearchQA task metadata changed")
    inv = source / "invocations" / f"{name}-initial-000001"
    counts = sum(row[0].startswith(inv.name + "-") for row in replies)
    judge_index = len({row[0].rsplit("-", 1)[0] for row in replies if row[0].startswith("source-")}) + 1
    judge, remaining = replay_judge(
        [r for r in settled(source, "judge", _ENDPOINT) if r[0].startswith(f"deepsearchqa-{judge_index}-")],
        manifest["budget"]["per_call_output"],
    )
    check = verify_web_episode(source, benchmark, {task.task_id: task}, judge, judge_index, inv, (saved, row),
                               counts, miniagent=False)
    with ThreadPoolExecutor(max_workers=1) as executor:
        (checked, _, _), proof = executor.submit(asyncio.run, check).result()
    if remaining or checked != snapshot:
        raise ValueError("DeepSearchQA independent grade did not match the sealed initial snapshot")
    entry = {"role": "initial", "repetition": 1, "snapshot_id": snapshot, "evidence": saved.name,
             "sha256": digest(saved), "reused": False,
             "witnesses": [{"file": f, "sha256": h} for f, h in proof["witnesses"].items()
                           if f.startswith("invocations/")]}
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "deepsearchqa-balance-stop",
        "source": str(source), "manifest_sha256": digest(source / "manifest.json"), "model_calls": 0,
        "discarded": {"provider": "provider-chat", "call_id": call, "state": "http_error"},
        "audits": {name: {"task_ids": [task.task_id], "source_split_checked": True, "executions": [entry]}},
        "first_missing_receipt": interruption,
    }, tail
