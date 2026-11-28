"""Replay the interrupted Pi source transport using settled BFCL developer receipts."""

from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import re
import sqlite3

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.provider import write_json


_ENDPOINT = "https://api.deepseek.com/chat/completions"
_INVOCATION = "source-000001"
_STOP = f"{_INVOCATION}-0003"


def _read(path):
    return json.loads(path.read_bytes())


def _normalize(request):
    """Ignore only Pi's disposable paths and timestamps in its empty-directory listing."""
    messages = list(request["messages"])
    system = messages[0]
    text, references = re.subn(
        r"/tmp/checkout-[a-z0-9_]{8}(?=/runtime/pi_native/reference|/AGENTS\.md)", "<checkout>",
        system["content"],
    )
    text, work = re.subn(r"(?m)^/tmp/flashrsi-pi-[a-z0-9_]{8}/work$", "<work>", text)
    if system["role"] != "system" or references != 4 or work != 1:
        raise ValueError("Unexpected Pi system path declarations")
    messages[0] = {**system, "content": text}
    if len(messages) >= 5:
        tool = messages[4]
        if tool["role"] != "tool":
            raise ValueError("Expected the archived Pi directory observation")
        rows = tool["content"].splitlines(keepends=True)
        if len(rows) != 5 or rows[0].strip() != "total 0" or rows[3].strip() != "---":
            raise ValueError("Expected the archived empty Pi directory")
        stamp = r"[A-Z][a-z]{2} +[0-9]{1,2} (?:[0-9]{2}:[0-9]{2}|[0-9]{4})"
        for index, entry in [(1, r"\."), (2, r"\.\.")]:
            rows[index], count = re.subn(
                r"(?<=nogroup )(\d+) " + stamp + " (?=" + entry + r"$)",
                r"\1 <mtime> ", rows[index],
            )
            if count != 1:
                raise ValueError("Unexpected Pi directory listing metadata")
        rows[4], count = re.subn(r"^/tmp/flashrsi-pi-[a-z0-9_]{8}/work$", "<work>", rows[4])
        if count != 1:
            raise ValueError("Unexpected Pi current work path")
        messages[4] = {**tool, "content": "".join(rows)}
    return {**request, "messages": messages}


class BFCLBalanceFirstCall:
    """Reuse the first two model responses then submit just the rejected third turn."""

    invocation = _INVOCATION
    prior = None

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        path = self.source / "manifest.json"
        old = _read(path)
        if (
            digest(path) != binding["manifest_sha256"]
            or old["image"] != image or old["upstream_commit"] != upstream
            or old["source"]["name"] != "bfcl" or old["algorithm"]["name"] != "rrsi"
            or old["harness"] != "pi" or old["model"] != "deepseek-flash"
            or old["runs_formal_eval"] is not False or old.get("first_source_call")
            or (self.source / "trust/selection.json").exists()
            or _read(self.source / "status.json")["status"] != "failed"
        ):
            raise ValueError("Expected the sealed BFCL RRSI × Pi development interruption")
        for key, value in recipe.items():
            if key != "first_source_call" and old.get(key) != value:
                raise ValueError(f"BFCL continuation changed {key}")
        invocation = self.source / "invocations" / self.invocation
        self.inputs = _read(invocation / "input.json")
        process, result = (_read(invocation / name) for name in ("process.json", "result.json"))
        receipt = _read(self.source / "environment-bfcl/000001.json")
        if (
            signature(self.inputs) != result["input_sha256"] or process["returncode"] != 0
            or process["inference_calls"] != 3
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": 3}]
            or result["document"]["status"] != "error"
            or receipt["status"] != "failed" or receipt["tools"] or receipt["handoffs"]
        ):
            raise ValueError("Expected the original partial BFCL episode with no native verdict")
        database = self.source / "provider-chat/deepseek-debug.sqlite3"
        self.rejection = verified_http_interruption(database, _STOP, _ENDPOINT)
        if self.rejection["http_status"] != 402:
            raise ValueError("Expected the original balance interruption")
        self.replies = [(key, _normalize(request), response, checksum)
                        for key, request, response, _, _, checksum in settled(
                            self.source, "chat", _ENDPOINT, witnessed_rejection=_STOP, rejected_state="http_error",
                        )]
        if [row[0] for row in self.replies] != [f"{_INVOCATION}-0001", f"{_INVOCATION}-0002"]:
            raise ValueError("Unexpected archived BFCL inference ordering")
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            (request,) = db.execute("SELECT request FROM calls WHERE call_id=?", (_STOP,)).fetchone()
        self.replies.append((_STOP, _normalize(json.loads(request)), None, self.rejection["request_sha256"]))
        ledger = ledger_status(database.parent)
        self.request_count = len(ledger["calls"])
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.spent = settled_spend(self.source, self.request_count)
        self.per_call_output = old["budget"]["per_call_output"]
        self.position = 0

    @property
    def used(self):
        return self.position == len(self.replies)

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, output, payload, invoke):
        config = dict(payload["config"])
        if Path(config["source_dir"]).resolve() != (output.parents[1] / "seed").resolve():
            raise ValueError("BFCL continuation must use its own isolated seed")
        config["source_dir"] = self.inputs["config"]["source_dir"]
        if {**payload, "config": config} != self.inputs:
            raise ValueError("BFCL source input changed during continuation")

        def call(protocol, body, request_id=None):
            if self.used:
                if request_id in {row[0] for row in self.replies}:
                    raise ValueError("Repeated archived BFCL source request")
                return invoke(protocol, body, request_id=request_id)
            expected, request, response, checksum = self.replies[self.position]
            current = {"thinking": {"type": "disabled"}, "stream": False, **body}
            ceiling = current.pop("max_completion_tokens", None)
            if ceiling is None:
                ceiling = current.pop("max_tokens", None)
            if type(ceiling) is not int or ceiling < 1 or "max_tokens" in current:
                raise ValueError("BFCL source request must have one completion cap")
            current["max_tokens"] = min(ceiling, self.per_call_output)
            if protocol != "chat" or request_id != expected or _normalize(current) != request:
                raise ValueError(f"BFCL request differs from its sealed receipt at {expected}")
            self.position += 1
            write_json(output / f"{expected}-archived.json", {
                "source": str(self.source), "call_id": expected, "request_sha256": checksum,
                "reused_model_reply": response is not None,
            })
            if response is None:
                return invoke(protocol, body, request_id=request_id)
            return response

        return call
