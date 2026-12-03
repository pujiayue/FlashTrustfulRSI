"""Resume a native web research rollout from recorded public tool replies."""

from collections import deque
from dataclasses import replace
import json
from pathlib import Path
import shlex
from threading import Lock
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.provider import write_json

from .deepsearch_audit import PublicChatAuditTail
from .runtime.public_search import PublicSearchTools
from .web_research import archived_public_tools
from .web_research_receipts import bind_web_episode_replay, replay_judge, verify_web_episode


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


def _openclaw_public_operations(replies, terminal):
    """Read only the public bridge calls and their recorded shell results."""
    operations, visited = [], set()
    bridge = ["python", "environment/tool.py"]
    for row, following in zip(replies, [r[1] for r in replies[1:]] + [terminal], strict=True):
        choice, = row[2]["choices"]
        call, = choice["message"]["tool_calls"]
        args = json.loads(call["function"]["arguments"])
        _require(choice["finish_reason"] == "tool_calls" and call["function"]["name"] == "exec"
                 and set(args) == {"command"}, "Expected the archived task-local retrieval tool")
        lexer = shlex.shlex(args["command"], posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
        _require(words[:3] == ["cd", "/workspace", "&&"], "The archived retrieval must stay in the task workspace")
        words = words[3:]
        if words in (
            [*bridge, "--list"],
            [*bridge, "--describe", "public_search", "&&", *bridge, "--describe", "read_result"],
        ):
            continue
        # The two bounded stdout views retained the entire JSON line.
        if words[4:] in (["2", ">&", "1", "|", "head", "-50"], ["2", ">&", "1", "|", "head", "-30"]):
            words = words[:4]
        commands = [words[:4], words[5:]] if len(words) == 9 and words[4] == "&&" else [words]
        result, = [m["content"] for m in following["messages"]
                   if m.get("role") == "tool" and m.get("tool_call_id") == call["id"]]
        records = [json.loads(text) for text in result.strip().splitlines()]
        for command, outcome in zip(commands, records, strict=True):
            _require(len(command) == 4 and command[:2] == bridge and isinstance(outcome, dict)
                     and command[2] in PublicSearchTools.schemas, "Unrecognized archived public task command")
            name, arguments = command[2], json.loads(command[3])
            if name == "public_search":
                _require(set(arguments) == {"query"} and isinstance(arguments["query"], str)
                         and isinstance(outcome.get("matches"), list), "Invalid archived search outcome")
                visited.update(hit["url"] for hit in outcome["matches"])
            else:
                _require(set(arguments) == {"url"} and isinstance(arguments["url"], str)
                         and (arguments["url"] in visited or outcome == {"error": "ValueError"}),
                         "Archived read is not bound to the public search results")
            operations.append({"tool": name, "arguments": arguments, "result": outcome})
    _require(bool(visited), "Missing a successful original public search")
    return operations


class OpenClawBrowseCompCompletion:
    """Continue the first MetaHarness source answer from the observed public results."""

    replay_worker_invocations = False

    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        state = _read(run / "status.json")
        _require(
            set(binding) == {"directory", "manifest_sha256", "openclaw_browsecomp_source_answer"}
            and digest(manifest) == binding["manifest_sha256"] and old["image"] == image
            and old["upstream_commit"] == upstream and old["model"] == "deepseek-flash"
            and old["scope"] == "development_only" and not old["formal_data_used"] and not old["runs_formal_eval"]
            and (old["algorithm"]["name"], old["harness"], old["source"]["name"]) == ("meta_harness", "openclaw", "browsecomp")
            and not any(old.get(k) for k in ("invocation_prefix", "resume_from", "first_source_call", "frozen"))
            and state["status"] == "failed" and not (run / "trust/selection.json").exists()
            and all(old.get(k) == v for k, v in recipe.items() if k != "invocation_prefix"),
            "Expected the original MetaHarness BrowseComp development interruption",
        )
        folder = run / "invocations" / _INVOCATION
        inputs, process, saved = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
        self.stopped = f"{_INVOCATION}-0011"
        _require(
            set(folder.parent.iterdir()) == {folder} and signature(inputs) == saved["input_sha256"]
            and saved["document"]["status"] == "error" and process["returncode"] == 0
            and process["inference_calls"] == 11 and process["wire_errors"] == [{"error_type": "TransportError", "calls": 11}]
            and not ledger_status(run / "provider-judge")["calls"],
            "Original OpenClaw source interruption does not match the archived process",
        )
        failure = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", self.stopped)
        _require(failure is not None, "Missing the original DeepSeek output-cap receipt")
        error, terminal, choice = failure
        _require(error == "ValueError: Empty or truncated completion" and choice["finish_reason"] == "length"
                 and not choice["message"].get("tool_calls"), "Expected a clipped final answer")
        replies = list(settled(run, "chat", _ENDPOINT, witnessed_rejection=self.stopped))
        _require([r[0] for r in replies] == [f"{_INVOCATION}-{i:04d}" for i in range(1, 11)],
                 "Unexpected tool-response sequence in the native BrowseComp source")
        operations = _openclaw_public_operations(replies, terminal)
        self.partial_target = PublicChatAuditTail(
            "source", _INVOCATION, inputs, replies, {"call_id": self.stopped, "reason": "max_output_tokens"},
            terminal, operations=operations, benchmark="browsecomp",
        )
        ledger = ledger_status(run / "provider-chat")
        self.usage = {"requests": len(ledger["calls"]), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(run, self.usage["requests"])

    def bind(self, runtime):
        tail = self.partial_target
        first = tail.bind_environment(runtime)

        async def run(agent, task):
            callback = runtime if tail.used else first
            return await callback(agent, task)

        return run

    def worker_transport(self, provider):
        return provider

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def verify_history(self, directory):
        self.partial_target.verify(directory)


class OpenClawBrowseCompBaselinePrefix:
    """Keep the recovered source grade when a stateless worker has yet to start."""

    replay_worker_invocations = False

    @classmethod
    async def prepare(cls, binding, recipe, image, upstream):
        from . import create_benchmark

        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        state = _read(run / "status.json")
        _require(
            set(binding) == {"directory", "manifest_sha256", "openclaw_browsecomp_recovered_baseline"}
            and digest(manifest) == binding["manifest_sha256"] and old["image"] == image
            and old["upstream_commit"] == upstream and old["scope"] == "development_only"
            and old["model"] == "deepseek-flash" and not old["formal_data_used"] and not old["runs_formal_eval"]
            and all(k == "invocation_prefix" or old.get(k) == v for k, v in recipe.items())
            and state["status"] == "failed"
            and state["error"] == "'OpenClawBrowseCompCompletion' object has no attribute 'original_editor_instruction'"
            and not (run / "trust/selection.json").exists()
            and sorted(p.name for p in (run / "invocations").iterdir()) == [_INVOCATION, "worker-000001"]
            and not any((run / "invocations/worker-000001").iterdir()),
            "Expected the completed BrowseComp source interrupted before the editor request",
        )
        initial = OpenClawBrowseCompCompletion(old["invocation_prefix"], recipe, image, upstream)
        (final,) = tuple(settled(run, "chat", _ENDPOINT))
        (choice,) = final[2]["choices"]
        tail = initial.partial_target
        note = {"role": "user",
                "content": "Use the public evidence already retrieved and return the requested final answer. Do not call more tools."}
        expected = {**tail.terminal, "messages": [*tail.terminal["messages"], note], "tool_choice": "none"}
        _require(final[:2] == (initial.stopped, expected)
                 and choice["finish_reason"] == "stop" and not choice["message"].get("tool_calls"),
                 "Recovered BrowseComp answer does not match the original continuation")
        trace = run / "trust/native/trajectories/00001-baseline.json"
        (row,) = _read(trace)["trajectories"]
        _require(choice["message"]["content"] == row["output"]
                 and row["messages"][-2]["operations"] == list(tail.operations),
                 "Recovered BrowseComp answer or observations changed")
        judges = tuple(settled(run, "judge", _ENDPOINT))
        _require(len(judges) == 1, "Expected the sole sealed independent BrowseComp judge")
        judge, unused = replay_judge(judges, old["budget"]["per_call_output"])
        benchmark = create_benchmark(old["source"])
        splits = benchmark.load()
        tasks = {t.task_id: t for group in ("train", "dev") for t in splits[group]}
        entry, proof = await verify_web_episode(
            run, benchmark, tasks, judge, 1, run / "invocations" / _INVOCATION, (trace, row),
            len(tail.replies) + 1, miniagent=False,
        )
        _require(not unused, "The sealed independent BrowseComp judge was not used")
        self = cls()
        self.source, self.original_source = run, initial.source
        self.archive = deque([entry])
        self.proof = {**proof, "actual_final_request_sha256": final[-1], "judge_request_sha256": judges[0][-1]}
        additional = (final, *judges)
        self.usage = dict(requests=initial.usage["requests"] + len(additional),
                          input_tokens=initial.usage["input_tokens"] + sum(r[3] for r in additional),
                          output_tokens=initial.usage["output_tokens"] + sum(r[4] for r in additional))
        self.spent = initial.spent + settled_spend(run, len(additional))
        return self

    def bind(self, runtime):
        return bind_web_episode_replay(self.archive, runtime)

    def worker_transport(self, provider):
        return provider

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def verify_history(self, directory):
        old = _read(self.source / "trust/events.json")
        new = _read(directory / "events.json")
        _require(not self.archive and new[:len(old)] == old,
                 "The resumed MetaHarness run changed its recovered native baseline")
        write_json(directory / "continued-browsecomp-baseline.json", {
            "source": str(self.source), "original_source": str(self.original_source),
            "baseline": self.proof, "model_calls_in_replay": 0,
        })
