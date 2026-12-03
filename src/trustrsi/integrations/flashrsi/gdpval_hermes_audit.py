"""Continue the missing Word answer using the archived Hermes conversation."""

import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.first_source_call import _pin_hermes_start, hermes_request
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.protocols.frozen import execution_plan
from trustrsi.provider import write_json

from .gdpval import GDPValWordEnvironment
from .gdpval_receipts import _invocation, verified_word_execution

_CHAT = "https://api.deepseek.com/chat/completions"
_FINAL = ("Use the work already recorded in this conversation. Return the complete requested Word deliverable "
          "as plain text with headings and paragraphs. Finish without any further tool calls.")


def _read(path):
    return json.loads(path.read_bytes())


def _message_identity(message):
    tools = [(call["id"], call["type"], call["function"]["name"], json.loads(call["function"]["arguments"]))
             for call in (message.get("tool_calls") or ())]
    return message["role"], message.get("content"), message.get("tool_call_id"), tools


def _verify_conversation(turns, terminal, document):
    """Match every provider turn, proposed tool and native observation to the terminal context."""
    messages = terminal["messages"]
    if ([_message_identity(message) for message in messages[1:]]
            != [_message_identity(message) for message in document["messages"] if message.get("role")]):
        raise ValueError("The terminal Hermes tool observations differ from the native transcript")
    for current, following in zip(turns, [*(row[1] for row in turns[1:]), terminal], strict=True):
        _, request, reply, *_ = current
        (choice,) = reply["choices"]
        prefix = request["messages"]
        tail = following["messages"][len(prefix):]
        if (choice["finish_reason"] != "tool_calls" or following["messages"][:len(prefix)] != prefix
                or not tail or _message_identity(tail[0]) != _message_identity(choice["message"])
                or any(message["role"] != "tool" for message in tail[1:])
                or [message["tool_call_id"] for message in tail[1:]]
                != [call["id"] for call in choice["message"]["tool_calls"]]):
            raise ValueError("An archived Hermes request lost its paid reply or tool observation")


class GDPValHermesAuditTail:
    """Answer from sealed observations without re-executing old tools."""

    def __init__(self, role, invocation, inputs, turns, terminal):
        self.role, self.invocation, self.inputs = role, invocation, inputs
        self.first, self.terminal = turns[0][1], terminal
        self.used = False
        self.proof = {
            "role": role, "resumed_call": f"{invocation}-{len(turns) + 1:04d}",
            "replayed_provider_requests": {row[0]: row[5] for row in turns},
            "terminal_request_sha256": signature(terminal), "additional_calls_in_replay": 0,
        }

    def bind(self, output, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if output.name != self.invocation or {**payload, "config": config} != self.inputs:
            raise ValueError("GDPVal continuation changed its original frozen task or snapshot")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if (self.used or protocol != "chat" or request_id != self.invocation + "-0001"
                    or hermes_request(_pin_hermes_start(actual, self.first)) != hermes_request(self.first)):
                raise ValueError("GDPVal Hermes did not match the first native invocation")
            messages = [*self.terminal["messages"], {"role": "user", "content": _FINAL}]
            self.used = True
            write_json(output / "continued-gdpval-hermes.json", self.proof)
            return invoke(protocol, {**self.terminal, "tool_choice": "none", "messages": messages},
                          request_id=self.proof["resumed_call"])

        return finish

    def verify(self, directory):
        if not self.used:
            raise ValueError("GDPVal Hermes did not consume its archived Word observations")
        write_json(directory / "continued-gdpval-audit.json", self.proof)


def reconcile_gdpval_hermes_audit(run):
    run = Path(run).resolve()
    path = run / "manifest.json"
    manifest = _read(path)
    state = _read(run / "status.json")
    trust = run / "trust"
    (audit,), (config,) = manifest["audits"], manifest["environments"]
    benchmark_name = "evoagentbench-gdpval-subset"
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
            != (benchmark_name, "skillopt", "hermes")
        or audit["benchmark"]["name"] != benchmark_name or config["name"] != "gdpval-word-rubric"
        or manifest["scope"] != "development_only" or manifest["model"] != "deepseek-flash"
        or manifest["formal_data_used"] is not False or manifest["runs_formal_eval"] is not False
        or manifest.get("resume_from") or state["status"] != "failed" or "TransportError" not in state["error"]
    ):
        raise ValueError("Expected the sealed GDPVal Hermes Word holdout interruption")
    name = audit["name"]
    bench = create_benchmark(audit["benchmark"])
    (task,) = bench.load()["test"]
    membership = manifest["input_membership"]
    if membership[name] != [task.task_id] or task.task_id in set().union(*membership["source"].values()):
        raise ValueError("GDPVal development holdout membership changed")
    env = GDPValWordEnvironment(SimpleNamespace(directory=run, config=config, native_benchmarks=(bench,)))
    env.prepare((task,))
    snapshots = _read(trust / "selection.json")["snapshots"]
    initial = snapshots["initial"]
    schedule = AuditSchedule(**manifest["audit_schedule"])
    checkpoints = {int(role[11:]): value for role, value in snapshots.items() if role.startswith("checkpoint-")}
    roles = [(role, repetition) for role, total, _ in
             execution_plan(schedule, initial, snapshots["selected"], checkpoints)
             for repetition in range(1, total + 1)]
    first = f"{name}-initial"
    role = f"{first}-rep2"
    if roles[:2] != [("initial", 1), ("initial", 2)] or {
        p.stem for p in trust.glob(f"{name}-*.json")
    } != {first}:
        raise ValueError("GDPVal initial-repeat prefix differs from the original audit")
    invocation = f"{role}-000001"
    folder = run / "invocations" / invocation
    _, inputs, process, document = _invocation(folder, initial["id"], False)
    count = process["inference_calls"]
    rejected = f"{invocation}-{count:04d}"
    if (count < 2 or inputs["original_prompt"] != env.submission_prompt(task) or document["status"] != "error"
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": count}]):
        raise ValueError("Expected the original Hermes tool rejection on the frozen repeat")
    receipt = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", rejected)
    if receipt is None:
        raise ValueError("Missing original official Hermes tool rejection")
    error, terminal, reply = receipt
    offered = {tool["function"]["name"] for tool in terminal["tools"]}
    calls = [tool["function"]["name"] for tool in reply["message"].get("tool_calls") or ()]
    if (error != "ValueError: Provider returned a tool outside the declared call contract"
            or reply["finish_reason"] != "tool_calls" or calls != ["replace_all"] or "replace_all" in offered):
        raise ValueError("Unexpected rejection on the frozen GDPVal repeat")
    actor = tuple(settled(run, "chat", _CHAT, witnessed_rejection=rejected))
    turns = [row for row in actor if row[0].startswith(invocation + "-")]
    if [row[0] for row in turns] != [f"{invocation}-{i:04d}" for i in range(1, count)]:
        raise ValueError("Original Hermes conversation lost a successful request")
    _verify_conversation(turns, terminal, document)
    judges = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _CHAT)}
    verified = verified_word_execution(run, first, "initial", 1, initial["id"], task=task,
                                       environment=env, judges=judges, actor_count=sum(
                                           row[0].startswith(first + "-000001-") for row in actor))
    (record,) = _read(trust / verified["evidence"])
    (graded,) = bench.grade((native_adapter.records.decode(
        {key: value for key, value in record.items() if key != "task"}, task=task),))
    if graded.metrics != record["metrics"]:
        raise ValueError("GDPVal sealed first-arm grade changed")
    tail = GDPValHermesAuditTail(role, invocation, inputs, turns, terminal)
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "gdpval-hermes-word-tool",
        "source": str(run), "manifest_sha256": digest(path), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": [verified]}},
        "discarded": {"provider": "provider-chat", "call_id": rejected, "state": "invalid_response"},
        "gdpval_audit_tail": tail.proof,
    }, tail
