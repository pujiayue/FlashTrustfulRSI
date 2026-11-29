"""Resume a native web research rollout from recorded public tool replies."""

from dataclasses import replace
import json
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.provider import write_json

from .runtime.public_search import PublicSearchTools
from .web_research import archived_public_tools


_ENDPOINT = "https://api.deepseek.com/chat/completions"
_INVOCATION = "source-000001"
_FINISH = "Use the evidence already retrieved. Give the concise final answer now without another tool call."


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _tool_results(request, reply, following):
    messages = request["messages"]
    next_messages = following["messages"]
    assistant = reply["choices"][0]["message"]
    _require(reply["choices"][0]["finish_reason"] == "tool_calls" and assistant.get("tool_calls")
             and next_messages[:len(messages) + 1] == [*messages, assistant],
             "Sealed source reply differs from the native conversation")
    results = []
    for call, output in zip(assistant["tool_calls"], next_messages[len(messages) + 1:], strict=True):
        tool = call["function"]
        args, content = json.loads(tool["arguments"]), json.loads(output["content"])
        _require(output["role"] == "tool" and output["tool_call_id"] == call["id"]
                 and tool["name"] in PublicSearchTools.schemas and isinstance(args, dict)
                 and isinstance(content, dict), "Invalid sealed public tool receipt")
        results.append({"tool": tool["name"], "arguments": args, "result": content})
    return results


class WebResearchCompletionPrefix:
    """Replay a first MiniAgent source task until its truncated final generation."""

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        old = _read(manifest)
        invocation = self.source / "invocations" / _INVOCATION
        state = _read(self.source / "status.json")
        _require(digest(manifest) == binding["manifest_sha256"] and old["image"] == image
                 and old["upstream_commit"] == upstream and old["model"] == "deepseek-flash"
                 and old["runs_formal_eval"] is False and old["source"]["name"] == "browsecomp"
                 and old["harness"] == "miniagent" and old["algorithm"]["name"] == "skillopt"
                 and not old.get("invocation_prefix") and not old.get("resume_from")
                 and state.get("status") == "failed" and state.get("error") == "Missing finished web research answer"
                 and set(invocation.parent.iterdir()) == {invocation}
                 and not (self.source / "trust/selection.json").exists(),
                 "Expected a sealed first BrowseComp development interruption")
        for key, value in recipe.items():
            _require(key == "invocation_prefix" or old.get(key) == value, "Source continuation changed " + key)

        ledger = ledger_status(self.source / "provider-chat")
        failed, = [row for row in ledger["calls"] if row["state"] != "success"]
        self.failed_id = failed["call_id"]
        db = self.source / "provider-chat/deepseek-debug.sqlite3"
        record = verified_invalid_chat_reply(db, self.failed_id)
        _require(record is not None and not ledger_status(self.source / "provider-judge")["calls"],
                 "Interrupted first source task already has a judge or lacks its official model receipt")
        error, self.terminal, choice = record
        _require(error == "ValueError: Empty or truncated completion" and choice.get("finish_reason") == "length"
                 and not choice["message"].get("tool_calls"), "Expected truncation before the source answer")
        replies = list(settled(self.source, "chat", _ENDPOINT, witnessed_rejection=self.failed_id))
        _require(bool(replies) and [row[0] for row in replies] + [self.failed_id] == [
            f"{_INVOCATION}-{i:04d}" for i in range(1, len(replies) + 2)], "Interrupted source requests are out of order")
        self.turns = [
            (identifier, request, response, _tool_results(request, response, following), seal)
            for (identifier, request, response, _, _, seal), following in zip(
                replies, [row[1] for row in replies[1:]] + [self.terminal], strict=True)
        ]
        result = _read(invocation / "result.json")
        self.inputs = _read(invocation / "input.json")
        process = _read(invocation / "process.json")
        native = result["document"]["native_result"]
        _require(signature(self.inputs) == result["input_sha256"] and not self.inputs["editing"]
                 and process["returncode"] == 0 and process["inference_calls"] == len(replies) + 1
                 and native["stop_reason"].startswith("llm_error:")
                 and native["answer"] in ("", "(no answer produced)")
                 and native["messages"] == self.terminal["messages"], "Sealed native first source task changed")
        self.usage = {"requests": len(ledger["calls"]), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(self.source, self.usage["requests"])
        self.position = self.tool_count = 0
        self.tools = None
        self.pending = []
        self.finishing = self.completed = False
        self.lock = Lock()

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def bind(self, runtime):
        async def run(agent, task):
            if self.completed:
                return await runtime(agent, task)
            _require(self.tools is None and agent.snapshot.id == self.inputs["snapshot_id"]
                     and task.question == self.inputs["prompt"], "Unexpected first source task or snapshot")
            token = archived_public_tools.set(self._make_tools)
            try:
                answer = await runtime(agent, task)
            finally:
                archived_public_tools.reset(token)
            _require(self.finishing and not self.pending, "Native rollout did not consume its sealed prefix")
            self.completed = True
            return answer

        return run

    def _make_tools(self, task):
        self.tools = PublicSearchTools(task)
        _require(self.tools.identity == self.inputs["environment"], "Frozen public tool environment changed")
        self.tools.call = self._reply_tool
        return self.tools

    def _reply_tool(self, body):
        with self.lock:
            for index, row in enumerate(self.pending):
                if body == {"name": row["tool"], "arguments": row["arguments"]}:
                    self.pending.pop(index)
                    if row["result"] != {"error": "Public lookup limit reached"}:
                        self.tools.records.append(row)
                    self.tool_count += 1
                    return row["result"]
        raise ValueError("Native tool request differs from its archived public result")

    def worker_transport(self, provider):
        def invoke(protocol, body, request_id=None):
            if self.completed:
                return provider.invoke(protocol, body, request_id=request_id)
            with self.lock:
                _require(self.tools is not None and not self.pending and not self.finishing and protocol == "chat",
                         "Unmatched call during frozen first source replay")
                current = {"stream": False, "thinking": {"type": "disabled"}, **body}
                if self.position < len(self.turns):
                    name, request, response, tools, _ = self.turns[self.position]
                    _require(request_id == name and current == request, "Historical public research request changed")
                    self.position += 1
                    self.pending = list(tools)
                    return response
                _require(request_id == self.failed_id and current == self.terminal, "Truncated source request changed")
                self.finishing = True
            messages = [*body["messages"], {"role": "user", "content": _FINISH}]
            return provider.invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    def verify_history(self, directory):
        _require(self.completed and self.tool_count == sum(len(row[3]) for row in self.turns),
                 "Archived public tool evidence was not fully replayed")
        write_json(directory / "continued-web-first-answer.json", {
            "source": str(self.source), "initial_snapshot": self.inputs["snapshot_id"],
            "replayed_model_requests": len(self.turns), "replayed_public_tool_replies": self.tool_count,
            "request_sha256": {row[0]: row[4] for row in self.turns},
            "retried_request": self.failed_id, "answer_instruction": _FINISH,
        })
