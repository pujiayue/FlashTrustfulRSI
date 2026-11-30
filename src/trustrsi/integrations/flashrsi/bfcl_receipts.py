"""Replay a complete BFCL simulator episode before resuming an interrupted source batch."""

from dataclasses import replace
import json
from pathlib import Path
import re
import shlex
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .bfcl import BFCLEnvironment, BFCLTools

_CHAT = "https://api.deepseek.com/chat/completions"
_FIRST_USER_TURN = "First user turn:\n"
_CONTINUED_USER_TURN = "Continue the same simulated conversation. Prior turns and tool results:\n"
_NEW_USER_TURN = "\nNew user turn:\n"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _observed_tool_rejections(content):
    # Hermes places console output in a JSON string, so the nested RPC body
    # can have escaped quotes. The original tool call identity remains exact.
    text = str(content).replace(r"\"", '"')
    return len(
        re.findall(
            r'\{\s*"error"\s*:\s*\{\s*"message"\s*:\s*"ValueError"\s*,\s*'
            r'"type"\s*:\s*"ftrsi_inference_error"\s*\}\s*\}',
            text,
        )
    )


def _redacted_schema_rejections(tool, response, *, shell="exec"):
    if response != "Error: tool execution failed" or tool["function"]["name"] != shell:
        return 0
    payload = json.loads(tool["function"]["arguments"])
    if shell == "bash" and isinstance(payload.get("description"), str):
        payload.pop("description")
    if set(payload) != {"command"} or not isinstance(payload["command"], str):
        return 0
    lexer = shlex.shlex(payload["command"], posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    tokens = list(lexer)
    if shell == "bash" and tokens[-3:] == ["2", ">&", "1"]:
        tokens = tokens[:-3]
    if tokens[:3] == ["cd", "/workspace", "&&"]:
        tokens = tokens[3:]
        path = "environment/tool.py"
    elif shell == "bash" and tokens[:3] == ["cd", "/workspace/environment", "&&"]:
        tokens = tokens[3:]
        path = "tool.py"
    else:
        path = "/workspace/environment/tool.py"
    command = ["python", path, "bfcl_call"]
    short_circuit = shell == "bash" and tokens[4:5] == ["&&"] and len(tokens) == 9
    if len(tokens) == 4:
        calls = (tokens,)
    elif short_circuit or (tokens[4:5] == [";"] and len(tokens) == 9):
        calls = (tokens[:4], tokens[5:])
    elif tokens[4:8] == [";", "echo", "---", ";"] and len(tokens) == 12:
        calls = (tokens[:4], tokens[8:])
    else:
        return 0
    for call in calls:
        if call[:3] != command:
            return 0
        args = json.loads(call[3])
        if not isinstance(args, dict):
            return 0
        field = "parameters" if shell == "bash" and "parameters" in args else "arguments"
        if (set(args) != {"name", field}
                or not isinstance(args["name"], str) or not isinstance(args[field], dict)):
            return 0
    return 1 if short_circuit else len(calls)


def _verify_rejected_tools(errors, calls, *, redacted_shell=None):
    """A recoverable ValueError must be the next model's tool observation."""
    for turn in {error["calls"] for error in errors}:
        _require(0 < turn < len(calls), "BFCL tool rejection has no following request")
        errors_on_turn = [e for e in errors if e["calls"] == turn]
        reply = calls[turn - 1][2]["choices"][0]["message"]
        tools = {tool["id"]: tool for tool in reply.get("tool_calls", ())}
        outputs = [msg for msg in calls[turn][1]["messages"]
                   if msg.get("role") == "tool" and msg.get("tool_call_id") in tools]
        observed = sum(_observed_tool_rejections(msg.get("content", "")) for msg in outputs)
        if redacted_shell:
            observed += sum(_redacted_schema_rejections(tools[msg["tool_call_id"]], msg.get("content"), shell=redacted_shell)
                            for msg in outputs)
        _require(
            observed == len(errors_on_turn)
            and all(e["error_type"] == "ValueError" for e in errors_on_turn),
            "Unverified BFCL runtime error in retained episode",
        )


def _original_prompt(inputs):
    return inputs.get("original_prompt", inputs["prompt"])


def _replay_conversation(simulator, tools, archive, turns):
    initial = simulator.initial["messages"]
    prompt = _FIRST_USER_TURN + json.dumps(initial, ensure_ascii=False)
    history = [{"initial": initial}]
    records = archive["tools"]
    cursor = 0
    handoffs = []
    for position, (inputs, output) in enumerate(turns):
        _require(_original_prompt(inputs) == prompt, "BFCL replay changed the user turn or prior transcript")
        if position + 1 < len(turns):
            next_prompt = _original_prompt(turns[position + 1][0])
            _require(next_prompt.startswith(_CONTINUED_USER_TURN), "Missing BFCL continuation prompt")
            transcript, separator, _ = next_prompt.removeprefix(_CONTINUED_USER_TURN).rpartition(_NEW_USER_TURN)
            _require(separator, "Missing BFCL continuation user turn")
            end = cursor + len(json.loads(transcript)[-1]["actions"])
            _require(end <= len(records), "BFCL transcript references unrecorded actions")
        else:
            end = len(records)
        for item in records[cursor:end]:
            _require(tools.call(item["request"]) == item["response"], "BFCL tool replay differed")
        if position < len(archive["handoffs"]):
            state = simulator.request({"operation": "current"})
            _require(output.strip() and state.get("event") == "user_turn", "Unexpected BFCL controller handoff")
            next_turn = simulator.request({"operation": "finish_turn"})
            handoffs.append({"type": "BFCLControllerHandoff", "reason": "native_target_finalized_turn",
                             "state": next_turn.get("event")})
            if position + 1 < len(turns):
                _require(next_turn.get("event") == "user_turn", "BFCL simulator has no next user turn")
                history.append({"actions": tools.records[cursor:end], "assistant_final": output})
                prompt = (_CONTINUED_USER_TURN + json.dumps(history, ensure_ascii=False)
                          + _NEW_USER_TURN + json.dumps(next_turn["messages"], ensure_ascii=False))
                history.append({"next_user_turn": next_turn["messages"]})
        cursor = end
    _require(handoffs == archive["handoffs"], "BFCL controller replay differed")


def replay_simulator(benchmark, task, config, archive, inputs, *, turns=()):
    """Independently regrade the archived tool operations and controller handoffs."""
    with TemporaryDirectory(prefix="trustrsi-bfcl-replay-") as temporary:
        work = Path(temporary)
        runtime = BFCLEnvironment(SimpleNamespace(
            directory=work, config=config, native_benchmarks=(benchmark,)))
        runtime.prepare((task,))
        _require(runtime.identity == archive["runtime"] == inputs["environment"],
                 "BFCL simulator implementation or bounds differ")
        simulator = runtime._start(task, work)
        try:
            tools = BFCLTools(simulator, runtime.identity)
            _replay_conversation(simulator, tools, archive, turns or ((inputs, ""),))
            _require(tools.records == archive["tools"]
                     and simulator.request({"operation": "grade"}) == archive["native"],
                     "BFCL official grade did not reproduce")
        finally:
            simulator.close()


class BFCLFirstEpisodePrefix:
    def __init__(self, binding, recipe, image, upstream):
        self.source = source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        old = _read(manifest)
        status = _read(source / "status.json")
        _require(
            digest(manifest) == binding["manifest_sha256"]
            and old["image"] == image
            and old["upstream_commit"] == upstream
            and old["model"] == "deepseek-flash"
            and old["source"]["name"] == "bfcl"
            and old["algorithm"]["name"] == "opro"
            and old["harness"] in ("pi", "hermes")
            and old["runs_formal_eval"] is False
            and not old.get("invocation_prefix")
            and status["status"] == "failed"
            and (
                "reached max_turns" in status["error"]
                or "tool_rpc_limit" in status["error"]
            )
            and not (source / "trust/selection.json").exists()
            and not (source / "trust/events.json").exists(),
            "Expected an interrupted native OPRO BFCL source batch",
        )
        cap = binding["bfcl_turn_limit"]
        (environment,) = old["environments"]
        _require(
            environment["name"] == "bfcl-native-runtime"
            and type(cap) is int
            and old["target"]["max_turns"] < cap <= 64
            and recipe["target"] == {**old["target"], "max_turns": cap}
            and recipe["environments"]
            == [{**environment, "report_remaining_calls": True}],
            "BFCL continuation may only clarify the native tool allowance and increase target turns",
        )
        for key, value in recipe.items():
            if key not in ("invocation_prefix", "target", "environments"):
                _require(old.get(key) == value, f"BFCL continuation changed {key}")
        calls = tuple(settled(source, "chat", _CHAT))
        _require(
            all(call.startswith("source-") for call, *_ in calls),
            "Unexpected BFCL worker call",
        )
        self.usage = dict(
            requests=len(calls),
            input_tokens=sum(row[3] for row in calls),
            output_tokens=sum(row[4] for row in calls),
        )
        self.spent = settled_spend(source, self.usage["requests"])
        self.proof_path = source / "environment-bfcl/000001.json"
        archive = _read(self.proof_path)
        _require(
            archive["status"] == "completed" and not archive["handoffs"],
            "Expected one finished BFCL target invocation and simulator episode",
        )
        checkpoint = archive["event"]["snapshot_id"]
        native_adapter.snapshots.load_verified(
            source / "trust/initial.json", snapshot_id=checkpoint
        )
        benchmark = create_benchmark(old["source"])
        splits = benchmark.load()
        (self.task,) = (
            task
            for split in ("train", "dev")
            for task in splits[split]
            if task.task_id == archive["event"]["task_id"]
        )
        inv = source / "invocations/source-000001"
        files = tuple(
            inv / filename for filename in ("input.json", "process.json", "result.json")
        )
        inputs, proc, saved = map(_read, files)
        target_calls = [call for call in calls if call[0].startswith("source-000001-")]
        document = saved["document"]
        _require(
            not proc["returncode"]
            and proc["inference_calls"] == len(target_calls) > 0
            and [row[0] for row in target_calls]
            == [f"source-000001-{seq:04d}" for seq in range(1, len(target_calls) + 1)]
            and saved["input_sha256"] == signature(inputs)
            and inputs["snapshot_id"] == checkpoint
            and document["status"] == "finished"
            and archive["event"]["task_checksum"]
            == self.task.metadata["task_checksum"],
            "Retained BFCL target does not match its official requests or task",
        )
        _verify_rejected_tools(proc["wire_errors"], target_calls)
        replay_simulator(benchmark, self.task, environment, archive, inputs)
        from flashrsi.core.agent import _config_record

        configuration = {
            "type": "RunConfig",
            "config": _config_record(inputs["config"]),
            "snapshot_id": checkpoint,
        }
        self.trajectory = native_adapter.records.decode(
            {
                **{
                    key: value
                    for key, value in document.items()
                    if key not in ("task", "messages")
                },
                "messages": (
                    configuration,
                    *document["messages"],
                    *archive["tools"],
                    archive["event"],
                ),
            },
            task=self.task,
        )
        self.snapshot_id = checkpoint
        self.used = False
        self.proof = {
            "episode_sha256": digest(self.proof_path),
            "target_calls": len(target_calls),
            "tool_rejections": len(proc["wire_errors"]),
            "witnesses": {
                str(path.relative_to(source)): digest(path) for path in files
            },
        }

    def remaining_budget(self, budget):
        return replace(
            budget,
            **{key: getattr(budget, key) - value for key, value in self.usage.items()},
        )

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if self.used:
                return await runtime(agent, task)
            _require(
                agent.snapshot.id == self.snapshot_id and task == self.task,
                "Native run did not start with the recovered BFCL episode",
            )
            self.used = True
            return self.trajectory

        return run

    def verify_history(self, directory):
        _require(self.used, "The native run did not use the recovered BFCL episode")
        write_json(
            directory / "continued-prefix.json",
            {
                "source": str(self.source),
                "native_task_id": self.task.task_id,
                **self.proof,
                "new_model_calls_in_replay": 0,
            },
        )
