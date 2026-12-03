"""Finish a frozen Word submission from its already-observed Codex transcript."""

from contextlib import closing
from hashlib import sha256
import json
import sqlite3

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.provider import write_json

from .gdpval_codex_source import GDPValCodexOutputContinuation
from .gdpval_receipts import _invocation
from .runtime.codex_archive import CodexResponseArchive, initial_codex_request_hash, pin_codex_date
from .runtime.responses import DeepSeekResponsesProvider, validate_response


def _tool_identity(item):
    return item["type"], item["call_id"], item["name"], json.loads(item["arguments"])


def _verify_conversation(turns, final):
    """Verify that the last request contains the prior tool calls and their original results."""
    for row, following in zip(turns, [*(item[1] for item in turns[1:]), final], strict=True):
        _, request, response, *_ = row
        validate_response(response)
        prefix = request["input"]
        new_input = following["input"]
        tail = new_input[len(prefix):]
        previous_calls = [_tool_identity(i) for i in response["output"] if i["type"] == "function_call"]
        if (
            new_input[:len(prefix)] != prefix or not previous_calls
            or any(i["type"] == "custom_tool_call" for i in response["output"])
            or [_tool_identity(i) for i in tail if i["type"] == "function_call"] != previous_calls
            or [i["call_id"] for i in tail if i["type"] == "function_call_output"]
                != [i[1] for i in previous_calls]
        ):
            raise ValueError("The archived Codex turn lost its paid reply or tool output")


class GDPValCodexFrozenFinalTail:
    """Keep the archived context while asking only for the missing Word text."""

    def __init__(self, role, folder, inputs, turns, terminal, rejected, receipt):
        self.role, self.invocation, self.inputs = role, folder.name, inputs
        self.first, self.terminal = turns[0][1], terminal
        self.date, _ = CodexResponseArchive._environment_identity(self.first)
        self.used = False
        self.proof = {
            "first_missing_call": rejected,
            "initial_request_sha256": initial_codex_request_hash(self.first),
            "invocation_sha256": digest(folder / "input.json"),
            "archived_request_sha256": {row[0]: row[5] for row in turns},
            "terminal_request_sha256": receipt["request_sha256"],
            "replacement_request_sha256": signature(GDPValCodexOutputContinuation._final_text(terminal)),
        }

    def prepare_bundle(self, bundle):
        pin_codex_date(bundle, self.date)

    def bind(self, output, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if output.name != self.invocation or {**payload, "config": config} != self.inputs:
            raise ValueError("GDPVal frozen task or original snapshot changed")

        def finish(protocol, body, request_id=None):
            live = {**body, "stream": False, "max_output_tokens": self.first["max_output_tokens"]}
            live.pop("client_metadata", None)
            if (self.used or protocol != "responses" or request_id != f"{self.invocation}-0001"
                    or initial_codex_request_hash(live) != self.proof["initial_request_sha256"]):
                raise ValueError("GDPVal did not regenerate the archived initial Codex request")
            self.used = True
            write_json(output / "continued-gdpval-frozen-codex.json", self.proof)
            return invoke(protocol, GDPValCodexOutputContinuation._final_text(self.terminal),
                          request_id=self.proof["first_missing_call"])

        return finish

    def verify(self, directory):
        if not self.used:
            raise ValueError("The frozen continuation did not consume the original observations")
        write_json(directory / "continued-gdpval-audit.json", self.proof)


def reconcile_frozen_balance_tail(run, role, snapshot, expected_prompt):
    """Verify a settled official 402 and the complete conversation preceding it."""
    folder = run / "invocations" / f"{role}-000001"
    _, inputs, process, document = _invocation(folder, snapshot, False)
    count = process["inference_calls"]
    rejected = f"{folder.name}-{count:04d}"
    db = run / "provider-responses/deepseek-debug.sqlite3"
    endpoint = DeepSeekResponsesProvider.endpoint
    receipt = verified_http_interruption(db, rejected, endpoint)
    if (receipt["http_status"] != 402 or inputs["original_prompt"] != expected_prompt
            or document["status"] != "error" or count <= 1
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": count}]):
        raise ValueError("Expected a settled Codex balance stop on the frozen Word arm")
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        (raw,) = connection.execute("SELECT request FROM calls WHERE call_id=?", (rejected,)).fetchone()
    if sha256((endpoint + "\0" + raw).encode()).hexdigest() != receipt["request_sha256"]:
        raise ValueError("The frozen Word request changed after the balance rejection")
    terminal = json.loads(raw)
    actors = tuple(settled(run, "responses", endpoint, witnessed_rejection=rejected, rejected_state="http_error"))
    turns = [row for row in actors if row[0].startswith(folder.name + "-")]
    if [row[0] for row in turns] != [f"{folder.name}-{i:04d}" for i in range(1, count)]:
        raise ValueError("The frozen Word arm lost a historic Responses request")
    _verify_conversation(turns, terminal)
    return GDPValCodexFrozenFinalTail(role, folder, inputs, turns, terminal, rejected, receipt), actors
