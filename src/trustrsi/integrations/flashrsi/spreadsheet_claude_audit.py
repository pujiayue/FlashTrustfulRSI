"""Recover a sealed Claude Code workbook audit at an evidenced interruption."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import Event
from types import SimpleNamespace

from trustrsi.deepseek_anthropic import MESSAGES_URL, native_inference_payload, validate_message
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.claude_receipts import reconcile_claude_audit
from trustrsi.evidence.claude_source import _ReplayClaudeSource, _TruncatedSourceTurn
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .spreadsheetbench2_receipts import _FORMULA_ADDRESS, verify_workbook_observations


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


class _SpreadsheetClaudeAuditTail(_ReplayClaudeSource):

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

    def take(self, output, payload):
        current = payload["config"]
        if (self.resumed or output.name != self.invocation
                or Path(current["source_dir"]).resolve() != (output.parents[1] / "seed").resolve()
                or {**payload, "config": {**current, "source_dir": self.inputs["config"]["source_dir"]}} != self.inputs):
            raise ValueError("Resumed Claude workbook invocation changed the original task or snapshot")

    def verify(self, destination):
        if not self.resumed or len(self.restored) != len(self.expected):
            raise ValueError("Claude Code did not consume its sealed workbook tool prefix")
        write_json(destination / "continued-spreadsheet-claude-audit.json", {**self.receipt, "reused": self.restored})


class SpreadsheetClaudeReadTail(_SpreadsheetClaudeAuditTail):
    """Replay settled tools and repair only the verified alias of a read-only call."""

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

class SpreadsheetClaudeBudgetTail(_SpreadsheetClaudeAuditTail):
    """Reuse completed workbook reads and continue the first unbilled turn."""

    def __init__(self, run, manifest):
        audit, = manifest["audits"]
        self.role = f"{audit['name']}-selected"
        self.invocation = f"{self.role}-000001"
        path = run / "invocations" / self.invocation
        self.inputs, process, result = (_read(path / f) for f in ("input.json", "process.json", "result.json"))
        count = process["inference_calls"]
        request = run / "provider-messages" / f"{self.invocation}-native-{count:04d}.json"
        stopped = _read(request)
        ledger = ledger_status(run / "provider-messages")
        task, = create_benchmark(audit["benchmark"]).load()["test"]
        task_hash = task.metadata["task_checksum"]
        failed_file, = (file for file in (run / "environment-spreadsheetbench2").glob("*.json")
                        if (row := _read(file))["status"] == "failed" and row["task_id"] == task.task_id)
        failed = _read(failed_file)
        if (
            (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
            != ("spreadsheetbench2", "modular_rsi", "claude_code")
            or manifest["scope"] != "development_only" or manifest["formal_data_used"]
            or manifest["runs_formal_eval"] or manifest.get("resume_from")
            or process["returncode"] or result["document"]["status"] != "error"
            or signature(self.inputs) != result["input_sha256"] or self.inputs["editing"]
            or self.inputs["environment"]["task_checksum"] != task_hash or failed["task_checksum"] != task_hash
            or self.inputs["environment"]["task_id"] != task.task_id
            or self.inputs["snapshot_id"] != _read(run / "trust/selection.json")["snapshots"]["selected"]["id"]
            or failed["submission"] is not None or failed["phase"] != "harness"
            or stopped["error_type"] != "BudgetExceeded"
            or stopped["error"] != "Insufficient remaining budget for this request reservation"
            or len(ledger["calls"]) != manifest["budget"]["requests"] or count != 18
        ):
            raise ValueError("Expected the sealed selected-workbook audit at its request ceiling")
        verify_workbook_observations(Path(task.env) / "environment/input.xlsx", failed["tools"])
        rows = [row for row in settled(run, "messages", MESSAGES_URL) if row[0].startswith(self.invocation + "-")]
        if [row[0] for row in rows] != [f"{self.invocation}-{i:04d}" for i in range(1, count)]:
            raise ValueError("Missing ordinal in the paid workbook turns")
        for _, _, reply, *_ in rows:
            validate_message(reply)
        self.expected = [(call, self.canonical(body), reply, checksum) for call, body, reply, _, _, checksum in rows]
        body, _ = native_inference_payload(stopped["body"], manifest["budget"]["per_call_output"])
        self.boundary = self.canonical(body)
        self.receipt = {"original": str(run), "unbilled_call": f"{self.invocation}-{count:04d}",
                        "unbilled_native_sha256": digest(request)}
        self.witnesses = [path / name for name in ("input.json", "process.json", "result.json")]
        self.witnesses.extend((request, failed_file))
        self.tails = {self.invocation: self}
        self.restored = []
        self.resumed = False
        self.ready = Event()

    def transport(self, provider, output):
        def resume(protocol, body, request_id):
            if not self.resumed and self.canonical(body) != self.boundary:
                raise ValueError("The unbilled workbook request changed in the isolated replay")
            return provider.invoke(protocol, body, request_id=request_id)

        return super().transport(SimpleNamespace(budget=provider.budget, db=provider.db, invoke=resume), output)


class SpreadsheetClaudeReviewTail(_SpreadsheetClaudeAuditTail):
    """Rebuild the workbook in a fresh sandbox and replace the undeclared review call."""

    role = "heldout-frozen"
    invocation = "heldout-frozen-000001"
    tool = "mcp__trustrsi_task__workbook_review"

    def __init__(self, run, manifest, index):
        path = run / "invocations" / self.invocation
        self.inputs, process, result = (_read(path / name) for name in ("input.json", "process.json", "result.json"))
        audit = manifest["audits"][0]
        task, = create_benchmark(audit["benchmark"]).load()["test"]
        count = process["inference_calls"]
        interrupted = f"{self.invocation}-{count:04d}"
        selection = _read(run / "trust/selection.json")["snapshots"]
        expected = {"provider": "provider-messages", "call_id": interrupted, "state": "invalid_response"}
        if (
            index["discarded"] != expected or process["returncode"] or count < 2
            or signature(self.inputs) != result["input_sha256"] or result["document"]["status"] != "error"
            or self.inputs["editing"] or self.inputs["snapshot_id"] != selection["initial"]["id"]
            or self.inputs["environment"]["task_id"] != task.task_id
            or self.inputs["environment"]["task_checksum"] != task.metadata["task_checksum"]
        ):
            raise ValueError("Expected the archived frozen worksheet with an undeclared review call")
        rows = [row for row in settled(run, "messages", MESSAGES_URL, witnessed_rejection=interrupted)
                if row[0].startswith(self.invocation + "-")]
        if [row[0] for row in rows] != [f"{self.invocation}-{i:04d}" for i in range(1, count)]:
            raise ValueError("Frozen workbook is missing settled Messages turns")
        db = run / "provider-messages/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as ledger:
            raw, answer, checksum, error = ledger.execute(
                "SELECT request,response,request_hash,error FROM calls WHERE call_id=? AND status='invalid_response'",
                (interrupted,),
            ).fetchone()
        request, answer = json.loads(raw), json.loads(answer)
        validate_message(answer)
        tools = {tool["name"] for tool in request["tools"]}
        if (error != f"ValueError: Provider returned an undeclared Messages tool: {self.tool}"
                or sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest() != checksum
                or self.tool in tools or _DECLARED not in tools
                or {item["name"] for item in answer["content"] if item["type"] == "tool_use"} != {self.tool}):
            raise ValueError("The interrupted workbook did not request the witnessed review tool")
        for _, _, reply, *_ in rows:
            validate_message(reply)
        self.expected = [(name, self.canonical(body), reply, sha) for name, body, reply, _, _, sha in rows]
        self.boundary = self.canonical(request)
        self.receipt = {"original": str(run), "rejected_request": interrupted, "request_sha256": checksum,
                        "invocation_sha256": digest(path / "input.json"), "stop_sha256": digest(path / "result.json")}
        self.tails = {self.invocation: self}
        self.restored = []
        self.resumed = False
        self.ready = Event()

    def transport(self, provider, output):
        def resume(protocol, body, request_id):
            if not self.resumed:
                if self.canonical(body) != self.boundary:
                    raise ValueError("The reconstructed workbook request differs at its rejected turn")
                body = deepcopy(body)
                content = body["messages"][-1]["content"]
                if body["messages"][-1]["role"] != "user" or not isinstance(content, list):
                    raise ValueError("Expected a native worksheet observation before the replacement request")
                content.append({"type": "text", "text": "Use only the declared workbook tools. "
                                "If the worksheet is complete, use the declared submission tool."})
                write_json(output / "continued-workbook-review.json",
                           {**self.receipt, "reused": self.restored, "replacement_request_sha256": signature(body)})
            return provider.invoke(protocol, body, request_id=request_id)

        return super().transport(SimpleNamespace(budget=provider.budget, db=provider.db, invoke=resume), output)


def reconcile_workbook_claude_review(run):
    manifest = _read(run / "manifest.json")
    if ((manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
            != ("spreadsheetbench2", "darwinx", "claude_code")
            or manifest["scope"] != "development_only" or manifest["formal_data_used"]
            or manifest["runs_formal_eval"] or manifest.get("resume_from")):
        raise ValueError("Expected the original interrupted DarwinX workbook audit")
    index = reconcile_claude_audit(run)
    (audit,) = index["audits"].values()
    if {(item["role"], item["repetition"]) for item in audit["executions"]} != {
            ("initial", 1), ("initial", 2), ("selected", 1), ("selected", 2)}:
        raise ValueError("Workbook continuation requires four verified native grades")
    tail = SpreadsheetClaudeReviewTail(run, manifest, index)
    return {**index, "reconciler": "spreadsheet-claude-undeclared-review", "interruption": tail.receipt}, tail


def reconcile_workbook_claude_budget(run):
    """Seal the two original grades and the witnessed selected-workbook interruption."""
    index = reconcile_claude_audit(run)
    (audit,) = index["audits"].values()
    if {(x["role"], x["repetition"]) for x in audit["executions"]} != {("initial", 1), ("initial", 2)}:
        raise ValueError("Expected the two original initial workbook grades")
    tail = SpreadsheetClaudeBudgetTail(run, _read(run / "manifest.json"))
    return {**index, "reconciler": "spreadsheet-claude-budget",
            "pending_witnesses": [{"file": str(file.relative_to(run)), "sha256": digest(file)}
                                  for file in tail.witnesses]}, tail
