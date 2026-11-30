"""Resume a Native OpenCode AppWorld control after a local request limit."""

import json
from pathlib import Path
import re

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json

from .appworld_receipts import _CHAT, _read, _require, completed_appworld_holdout_arms
from .balance_source import ChatBalanceTail
from .openclaw_recovery import _last_tool_messages


_OPENCODE_INSTRUCTION_PATH = re.compile(
    r"(?m)^Instructions from: /tmp/checkout-[a-z0-9_]{8}/(AGENTS\.md|SOUL\.md)$"
)
_DOCS_LIST_COMMAND = (
    "cd /tmp && python /workspace/environment/tool.py appworld_api "
    "'{\"operation\":\"docs\",\"app\":\"spotify\"}' > d.json; echo exit=$?; ls -la d.json"
)
_DOCS_LIST_OUTPUT = re.compile(r"(exit=0\n-rw-r--r-- 1 nobody nogroup [0-9]+ )"
                               r"[A-Z][a-z]{2}\s+[0-9]{1,2} [0-9]{2}:[0-9]{2}( d\.json\n)")


class AppWorldFrozenBudgetTail(ChatBalanceTail):
    def __init__(self, run, role, inputs, requests, document, cap):
        self.source, self.role, self.inputs = run, role, inputs
        self.invocation = f"{role}-000001"
        self.per_call_output = cap
        self.position = 0
        self.dispatched = False
        self.replies = [(name, self.normalize(request), response, checksum)
                        for name, request, response, _, _, checksum in requests]
        _, request, response, *_ = requests[-1]
        tool_messages = _last_tool_messages(document, response, len(requests) - 1)
        self.next_call = f"{self.invocation}-{len(requests) + 1:04d}"
        self.next_messages = self.normalize({"messages": [*request["messages"], *tool_messages]})["messages"]

    @staticmethod
    def normalize(request):
        messages, listing_ids = [], set()
        arguments = json.dumps({"command": _DOCS_LIST_COMMAND}, separators=(",", ":"))
        for message in request["messages"]:
            role, content = message["role"], message.get("content")
            if role == "assistant" and (calls := message.get("tool_calls")):
                listing_ids.update(
                    call["id"] for call in calls
                    if call["function"] == {"name": "bash", "arguments": arguments}
                )
                content = None if content == "" else content
                normalized_calls = []
                for index, call in enumerate(calls):
                    native = dict(call)
                    if native.get("index") == index:
                        native.pop("index")
                    function = native["function"]
                    normalized_calls.append({**native, "function": {**function,
                        "arguments": json.loads(function["arguments"])}})
                message = {**message, "tool_calls": normalized_calls}
            if role == "system" and isinstance(content, str):
                content = _OPENCODE_INSTRUCTION_PATH.sub(r"Instructions from: <checkout>/\1", content)
            if role == "tool" and message["tool_call_id"] in listing_ids and isinstance(content, str):
                if _DOCS_LIST_OUTPUT.fullmatch(content):
                    content = _DOCS_LIST_OUTPUT.sub(r"\1<copy time>\2", content)
            messages.append({**message, "content": content} if "content" in message else message)
        return {**request, "messages": messages}

    def bind(self, output, payload, invoke):
        def resume(protocol, body, request_id=None):
            if not self.dispatched:
                _require(
                    protocol == "chat" and request_id == self.next_call
                    and self.normalize(body)["messages"] == self.next_messages,
                    "The unbilled AppWorld request must follow the final recorded tool result",
                )
                self.dispatched = True
            return invoke(protocol, body, request_id=request_id)

        return super().bind(output, payload, resume)

    def verify(self, directory):
        _require(self.used and self.dispatched, "The AppWorld control did not reach its verified request boundary")
        write_json(directory / "continued-appworld-frozen-budget.json", {
            "source": str(self.source), "next_call": self.next_call,
            "retained": [{"call_id": row[0], "sha256": row[-1]} for row in self.replies],
        })


def reconcile_appworld_frozen_budget(run, budget):
    run = Path(run).resolve()
    manifest_path = run / "manifest.json"
    manifest, state = _read(manifest_path), _read(run / "status.json")
    audit, = manifest["audits"]
    name = audit["name"]
    old_budget = manifest["budget"]
    requests = budget["requests"]
    _require(
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"]) == ("appworld", "rrsi", "opencode")
        and manifest["scope"] == "development_only" and not manifest["formal_data_used"]
        and not manifest["runs_formal_eval"] and manifest["model"] == "deepseek-flash"
        and not manifest.get("resume_from") and audit["benchmark"]["name"] == "appworld"
        and state["status"] == "failed"
        and budget == {**old_budget, "requests": requests} and type(requests) is int
        and 0 < requests - old_budget["requests"] <= 64,
        "Only the original bounded AppWorld request allowance may increase",
    )
    task, snapshots, _, entries = completed_appworld_holdout_arms(run, manifest, audit)
    role = f"{name}-frozen"
    invocation = f"{role}-000001"
    folder = run / "invocations" / invocation
    files = tuple(folder / f for f in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, files)
    document = result["document"]
    rows = tuple(settled(run, "chat", _CHAT))
    prefix = [row for row in rows if row[0].startswith(f"{invocation}-")]
    _require(
        inputs["snapshot_id"] == snapshots["initial"]["id"] and inputs["environment"] == {"task_id": task.task_id}
        and inputs.get("original_prompt", inputs["prompt"]) == task.question
        and result["input_sha256"] == signature(inputs) and process["returncode"] == 0
        and document["status"] == "error" and len(rows) == old_budget["requests"] and len(prefix) == 14
        and process["wire_errors"] == [{"error_type": "BudgetExceeded", "calls": len(prefix) + 1}]
        and process["inference_calls"] == len(prefix) + 1
        and [row[0] for row in prefix] == [f"{invocation}-{i:04d}" for i in range(1, len(prefix) + 1)],
        "Expected a locally blocked AppWorld control after its 14 settled requests",
    )
    tail = AppWorldFrozenBudgetTail(run, role, inputs, prefix, document, old_budget["per_call_output"])
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "appworld-frozen-budget",
        "source": str(run), "manifest_sha256": digest(manifest_path), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
        "first_unbilled_call": tail.next_call,
        "witnesses": {str(path.relative_to(run)): digest(path) for path in files},
    }, tail
