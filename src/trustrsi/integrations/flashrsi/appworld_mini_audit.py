"""Resume the initial AppWorld MiniAgent control after a malformed tool reply."""

import json
from pathlib import Path

from trustrsi.core.results import content_digest
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .appworld_receipts import _CHAT, _read, _require
from .balance_source import ChatBalanceTail


class AppWorldMiniAuditTail(ChatBalanceTail):
    def __init__(self, run, manifest, role, invocation, retained, rejected):
        self.source, self.role, self.invocation = run, role, invocation
        self.inputs = _read(run / "invocations" / invocation / "input.json")
        self.position = 0
        self.per_call_output = manifest["budget"]["per_call_output"]
        self.remaining = self.inputs["config"]["max_turns"]
        self.tails = {invocation: self}
        self.replies = [(name, request, response, checksum) for name, request, response, _, _, checksum in retained]
        self.replies.append((rejected[0], rejected[1], None, content_digest(rejected[1])))
        self.dispatched = False

    @staticmethod
    def normalize(request):
        return request

    def take(self, directory, payload):
        _require(directory.name == self.invocation, "Only the incomplete initial AppWorld arm may consume this archive")
        self.payload = payload

    def bind(self, invoke, out):
        def resume(protocol, body, request_id=None):
            if not self.dispatched:
                _require(protocol == "chat" and request_id == self.replies[-1][0],
                         "Expected the malformed AppWorld turn after all four historical replies")
                self.dispatched = True
                body = {**body, "messages": [*body["messages"], {
                    "role": "user",
                    "content": "Continue the same task. The previous tool arguments were invalid JSON and were not executed. "
                               "Use only the declared tools and valid JSON arguments.",
                }]}
            return invoke(protocol, body, request_id=request_id)

        return super().bind(out, self.payload, resume)

    def verify(self, directory):
        _require(self.used and self.dispatched, "The original AppWorld arm did not consume its sealed requests")
        write_json(directory / "continued-appworld-mini-audit.json", {
            "source": str(self.source), "role": self.role, "retry": self.replies[-1][0],
            "retained": [{"call_id": row[0], "sha256": row[-1]} for row in self.replies[:-1]],
        })


def reconcile_appworld_mini_audit(run):
    run = Path(run).resolve()
    manifest_path = run / "manifest.json"
    manifest, state = _read(manifest_path), _read(run / "status.json")
    audit, = manifest["audits"]
    name = audit["name"]
    trust = run / "trust"
    _require(
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        == ("appworld", "darwinx", "miniagent")
        and manifest["scope"] == "development_only" and not manifest["formal_data_used"]
        and not manifest["runs_formal_eval"] and manifest["model"] == "deepseek-flash"
        and not manifest.get("resume_from") and audit["benchmark"]["name"] == "appworld"
        and state["status"] == "failed" and state["error"] == "AppWorld target did not finish"
        and not list(trust.glob(f"{name}-*.json")),
        "Expected the ungraded original DarwinX AppWorld initial arm",
    )
    task, = create_benchmark(audit["benchmark"]).load()["test"]
    role = f"{name}-initial"
    invocation = f"{role}-000001"
    folder = run / "invocations" / invocation
    files = tuple(folder / path for path in ("input.json", "process.json", "result.json"))
    inputs, process, outcome = map(_read, files)
    selection = _read(trust / "selection.json")["snapshots"]
    native = outcome["document"]["native_result"]
    _require(
        manifest["input_membership"][name] == [task.task_id]
        and task.task_id not in {key for ids in manifest["input_membership"]["source"].values() for key in ids}
        and inputs["snapshot_id"] == selection["initial"]["id"] and inputs["environment"] == {"task_id": task.task_id}
        and not inputs["editing"] and inputs["edit_inputs"] is None
        and outcome["input_sha256"] == signature(inputs) and process["returncode"] == 0
        and process["inference_calls"] == native["turns"] == 5 and native["stop_reason"].startswith("llm_error:"),
        "Malformed MiniAgent reply is not bound to this frozen AppWorld task",
    )
    call_id = f"{invocation}-0005"
    ledger = run / "provider-chat/deepseek-debug.sqlite3"
    error, request, reply = verified_invalid_chat_reply(ledger, call_id)
    tool, = reply["message"]["tool_calls"]
    function = tool["function"]
    _require(function["name"] == "appworld_api" and reply["finish_reason"] == "tool_calls",
             "Expected one rejected AppWorld tool call")
    try:
        json.loads(function["arguments"])
    except json.JSONDecodeError as exc:
        _require(error == f"JSONDecodeError: {exc}", "The provider did not reject the recorded malformed JSON")
    else:
        raise ValueError("Expected malformed, unexecuted AppWorld arguments")
    retained = [row for row in settled(run, "chat", _CHAT, witnessed_rejection=call_id)
                if row[0].startswith(f"{invocation}-")]
    _require([row[0] for row in retained] == [f"{invocation}-{i:04d}" for i in range(1, 5)],
             "The incomplete AppWorld arm must retain all four successful requests")
    tail = AppWorldMiniAuditTail(run, manifest, role, invocation, retained, (call_id, request))
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "appworld-mini-invalid",
        "source": str(run), "manifest_sha256": digest(manifest_path), "audits": {}, "model_calls": 0,
        "discarded": {"provider": "provider-chat", "call_id": call_id, "state": "invalid_response"},
        "witnesses": {str(path.relative_to(run)): digest(path) for path in files},
    }, tail
