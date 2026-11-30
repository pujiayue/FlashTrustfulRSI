"""Reopen a BFCL episode at its unissued native request."""

from copy import deepcopy
import json
import re

from trustrsi.evidence.first_source_call import checkout_request
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json

from .bfcl_receipts import _CHAT, _FIRST_USER_TURN, _original_prompt, _read, _require


def _checkout(body):
    (root,) = set(re.findall(r"(?m)^Instructions from: (/tmp/checkout-[a-z0-9_]{8})/(?:AGENTS\.md|SOUL\.md)$",
                            body["messages"][0]["content"]))
    return root


def _tool_arguments(call, checkout, replacement):
    arguments = json.loads(call["function"]["arguments"])
    listing = f"ls /workspace 2>/dev/null; ls {checkout} 2>/dev/null | head -50"
    if call["function"]["name"] == "bash" and arguments.get("command") == listing:
        arguments["command"] = listing.replace(checkout, replacement)
    return json.dumps(arguments, ensure_ascii=False, sort_keys=True)


def _normalized(body):
    original = _checkout(body)
    request = deepcopy(checkout_request(body))
    for message in request["messages"]:
        if message["role"] == "assistant" and message.get("tool_calls") and message.get("content") == "":
            message["content"] = None
        for call in message.get("tool_calls", ()):
            call["function"]["arguments"] = _tool_arguments(call, original, "<native checkout>")
    return request


def _after_tools(request, reply, outputs):
    (choice,) = reply["choices"]
    assistant = choice["message"]
    calls = assistant["tool_calls"]
    _require(choice["finish_reason"] == "tool_calls" and calls, "BFCL replay expected a complete tool response")
    tools = []
    for index, call in enumerate(calls):
        _require(call.get("index", index) == index, "Unexpected BFCL tool response order")
        result = outputs.pop(call["id"])
        _require(result["ok"] is True and result["tool"] == call["function"]["name"]
                 and isinstance(result["output"], str), "Missing archived BFCL tool output")
        tools.append({"role": "tool", "tool_call_id": call["id"], "content": result["output"]})
    return {**request, "messages": [
        *request["messages"], {
            "role": assistant["role"], "content": assistant["content"],
            "tool_calls": [{key: call[key] for key in ("id", "type", "function")} for call in calls],
        }, *tools,
    ]}


class BFCLBudgetTail:
    unbilled_worker = None

    def __init__(self, run, target, episode, manifest, *, invocation):
        self.invocation = invocation
        files = tuple(target / name for name in ("input.json", "process.json", "result.json"))
        self.inputs, process, result = map(_read, files)
        failure = _read(episode)
        total = tuple(settled(run, "chat", _CHAT))
        self.replies = [row for row in total if row[0].startswith(target.name + "-")]
        number = len(self.replies) + 1
        boundary = f"{target.name}-{number:04d}"
        document = result["document"]
        _require(
            failure["status"] == "failed"
            and not failure["handoffs"] and failure["error_type"] == "RuntimeError"
            and _original_prompt(self.inputs).startswith(_FIRST_USER_TURN)
            and signature(self.inputs) == result["input_sha256"] and document["status"] == "error"
            and not process["returncode"] and process["inference_calls"] == number
            and process["wire_errors"] == [{"error_type": "BudgetExceeded", "calls": number}]
            and manifest["replayed_usage"]["requests"] + len(total) == manifest["budget"]["requests"]
            and [row[0] for row in self.replies] == [f"{target.name}-{i:04d}" for i in range(1, number)]
            and self.replies and not any(row[0] == boundary for row in total),
            "The BFCL source did not stop at an unissued development request",
        )
        self.task_id = failure["task_id"]
        starts = {row["id"]: row for row in document["messages"] if row.get("type") == "tool_start"}
        outputs = {row["id"]: row["result"] for row in document["messages"] if row.get("type") == "tool_end"}
        for _, request, reply, *_ in self.replies:
            for call in reply["choices"][0]["message"]["tool_calls"]:
                start = starts.pop(call["id"])
                _require(start["name"] == call["function"]["name"]
                         and start["arguments"] == json.loads(call["function"]["arguments"]),
                         "BFCL target transcript changed the official tool request")
        _require(not starts, "Unmatched native BFCL tool starts")
        for i, (_, request, reply, *_) in enumerate(self.replies):
            self.pending = _after_tools(request, reply, outputs)
            if i + 1 < len(self.replies):
                _require(_normalized(self.pending) == _normalized(self.replies[i+1][1]),
                         "A subsequent official request changed its BFCL transcript")
        _require(not outputs, "Unmatched native BFCL tool observations")
        self.index = 0
        self.used = False
        self.proof = {"source": str(run), "original_unissued_call": boundary,
                      "retained_calls": [row[0] for row in self.replies],
                      "files": {str(p.relative_to(run)): digest(p) for p in (*files, episode)}}

    def bind(self, out, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        _require(out.name == self.invocation and {**payload, "config": config} == self.inputs,
                 "The resumed BFCL source task, snapshot, or environment changed")

        def transport(protocol, body, request_id=None):
            if self.used:
                return invoke(protocol, body, request_id=request_id)
            _require(protocol == "chat" and request_id == f"{self.invocation}-{self.index+1:04d}",
                     "Unexpected native BFCL replay request")
            actual = {"thinking": {"type": "disabled"}, "stream": False, **body}
            if self.index == len(self.replies):
                _require(_normalized(actual) == _normalized(self.pending), "The unissued BFCL request changed")
                self.used = True
                write_json(out / "continued-bfcl-budget.json", {**self.proof, "first_new_call": request_id})
                return invoke(protocol, body, request_id=request_id)
            _, expected, response, *_ = self.replies[self.index]
            _require(_normalized(actual) == _normalized(expected), "The archived BFCL readback changed")
            self.index += 1
            reply = deepcopy(response)
            for call in reply["choices"][0]["message"]["tool_calls"]:
                call["function"]["arguments"] = _tool_arguments(call, _checkout(expected), _checkout(actual))
            return reply

        return transport
