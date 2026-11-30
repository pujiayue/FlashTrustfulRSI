"""Recover a sealed Claude Code workbook audit after a misspelled read-tool name."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from threading import Event

from trustrsi.deepseek_anthropic import MESSAGES_URL, validate_message
from trustrsi.evidence.claude_source import _ReplayClaudeSource, _TruncatedSourceTurn
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json

from .spreadsheetbench2_receipts import _FORMULA_ADDRESS


def _read(path):
    return json.loads(path.read_bytes())


_DECLARED = "mcp__trustrsi_task__workbook_read"
_MISSPELLED = "mcp__trustrsi_task__workbook_workbook_read"


def _restore_read_name(request, response):
    tools = {tool["name"]: tool for tool in request["tools"]}
    (block,) = response["content"]
    args = block["input"]
    coordinates = ("first_col", "first_row", "last_col", "last_row")
    if (
        (_DECLARED not in tools or _MISSPELLED in tools)
        or block["type"] != "tool_use" or block["name"] != _MISSPELLED
        or set(args) != {"sheet", *coordinates} or not isinstance(args["sheet"], str) or not args["sheet"]
        or any(type(args[key]) is not int or args[key] < 1 for key in coordinates)
        or args["first_col"] > args["last_col"] or args["first_row"] > args["last_row"]
        or set(tools[_DECLARED]["input_schema"]["properties"]) != set(args)
    ):
        raise ValueError("Expected the witnessed misspelling of the declared workbook read tool")
    return {**response, "content": [{**block, "name": _DECLARED}]}


class SpreadsheetClaudeReadTail(_ReplayClaudeSource):
    """Replay settled tools and repair only the verified alias of a read-only call."""

    @staticmethod
    def canonical(request):
        body = _TruncatedSourceTurn.canonical(request)
        reads = {
            part["id"] for message in body["messages"]
            if message["role"] == "assistant" and isinstance(message["content"], list)
            for part in message["content"]
            if isinstance(part, dict) and part.get("type") == "tool_use" and part["name"] == _DECLARED
        }
        for message in body["messages"]:
            if message["role"] != "user" or not isinstance(message["content"], list):
                continue
            for part in message["content"]:
                if part.get("type") != "tool_result" or part["tool_use_id"] not in reads:
                    continue
                for block in part.get("content", ()):
                    if block.get("type") != "text" or not _FORMULA_ADDRESS.search(block["text"]):
                        continue
                    value = json.loads(block["text"])
                    if set(value) == {"cells"}:
                        value["cells"] = {
                            cell: _FORMULA_ADDRESS.sub(r"<\1 object>", text)
                            if isinstance(text, str) and _FORMULA_ADDRESS.fullmatch(text) else text
                            for cell, text in value["cells"].items()
                        }
                        block["text"] = json.dumps(value, ensure_ascii=False)
        return body

    def __init__(self, run, manifest, index):
        self.role = f"{manifest['audits'][0]['name']}-initial-rep2"
        self.invocation = f"{self.role}-000001"
        archived_call = f"{self.invocation}-0018"
        if (
            (manifest["source"]["name"], manifest["harness"], manifest["algorithm"]["name"])
            != ("spreadsheetbench2", "claude_code", "adas")
            or manifest["scope"] != "development_only" or manifest["formal_data_used"] or manifest["runs_formal_eval"]
            or manifest.get("resume_from") or index["discarded"]
            != {"provider": "provider-messages", "call_id": archived_call, "state": "invalid_response"}
        ):
            raise ValueError("Expected the supported sealed workbook read interruption")
        directory = run / "invocations" / self.invocation
        self.inputs, process, result = (_read(directory / p) for p in ("input.json", "process.json", "result.json"))
        accepted = [row for row in settled(run, "messages", MESSAGES_URL, witnessed_rejection=archived_call)
                    if row[0].startswith(self.invocation + "-")]
        if (process["returncode"] or process["inference_calls"] != 18 or result["document"]["status"] != "error"
                or signature(self.inputs) != result["input_sha256"] or self.inputs["editing"]
                or [row[0] for row in accepted] != [f"{self.invocation}-{i:04d}" for i in range(1, 18)]):
            raise ValueError("Claude Code workbook prefix differs from the original terminal invocation")
        db = run / "provider-messages" / "deepseek-debug.sqlite3"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as ledger:
            request, response, checksum, error = ledger.execute(
                "SELECT request,response,request_hash,error FROM calls WHERE call_id=? AND status='invalid_response'",
                (archived_call,),
            ).fetchone()
        request, response = json.loads(request), json.loads(response)
        validate_message(response)
        if error != f"ValueError: Provider returned an undeclared Messages tool: {_MISSPELLED}":
            raise ValueError("The archived response was rejected for a different tool error")
        recovered = _restore_read_name(request, response)
        for _, _, answer, *_ in accepted:
            validate_message(answer)
        self.expected = [(name, self.canonical(body), reply, sha) for name, body, reply, _, _, sha in accepted]
        self.expected.append((archived_call, self.canonical(request), deepcopy(recovered), checksum))
        self.receipt = {"original": str(run), "recovered_call": archived_call, "recovered_request_sha256": checksum,
                        "archived_name": _MISSPELLED, "declared_name": _DECLARED}
        self.tails = {self.invocation: self}
        self.restored = []
        self.resumed = False
        self.ready = Event()

    def take(self, output, payload):
        current = payload["config"]
        if (self.resumed or output.name != self.invocation
                or Path(current["source_dir"]).resolve() != (output.parents[1] / "seed").resolve()
                or {**payload, "config": {**current, "source_dir": self.inputs["config"]["source_dir"]}} != self.inputs):
            raise ValueError("Resumed Claude workbook invocation changed the original task or snapshot")

    def verify(self, destination):
        if not self.resumed or len(self.restored) != 18:
            raise ValueError("Claude Code did not consume its sealed workbook tool prefix")
        write_json(destination / "continued-spreadsheet-claude-audit.json", {**self.receipt, "reused": self.restored})
