"""Shared source transport for a verified DeepSeek developer balance interruption."""

from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.provider import write_json


_ENDPOINT = "https://api.deepseek.com/chat/completions"
_INVOCATION = "source-000001"


def _read(path):
    return json.loads(path.read_bytes())


class ChatBalanceTail:
    """Verify archived Chat Completions before issuing the next missing request."""

    @property
    def used(self):
        return self.position == len(self.replies)

    def bind(self, output, payload, invoke):
        config = dict(payload["config"])
        if Path(config["source_dir"]).resolve() != (output.parents[1] / "seed").resolve():
            raise ValueError("Continuation must use its own isolated seed")
        config["source_dir"] = self.inputs["config"]["source_dir"]
        if {**payload, "config": config} != self.inputs:
            raise ValueError("Source input changed during continuation")
        archived_ids = {f"{output.name}-{row[0].rsplit('-', 1)[-1]}" for row in self.replies}

        def call(protocol, body, request_id=None):
            if self.used:
                if request_id in archived_ids:
                    raise ValueError("Repeated archived source request")
                return invoke(protocol, body, request_id=request_id)

            original, request, response, checksum = self.replies[self.position]
            ordinal = original.rsplit("-", 1)[-1]
            expected = f"{output.name}-{ordinal}"
            current = {"thinking": {"type": "disabled"}, "stream": False, **body}
            ceiling = current.pop("max_completion_tokens", None)
            if ceiling is None:
                ceiling = current.pop("max_tokens", None)
            if type(ceiling) is not int or ceiling < 1 or "max_tokens" in current:
                raise ValueError("Source request must have one completion cap")
            current["max_tokens"] = min(ceiling, self.per_call_output)
            if protocol != "chat" or request_id != expected or self.normalize(current) != request:
                raise ValueError(f"Request differs from its sealed receipt at {original}")
            proof = {"source": str(self.source), "call_id": expected, "request_sha256": checksum,
                     "reused_model_reply": response is not None}
            if expected != original:
                proof["original_call_id"] = original
            write_json(output / f"{expected}-archived.json", proof)
            self.position += 1
            if response is not None:
                return response
            return invoke(protocol, body, request_id=request_id)

        return call


class BalanceFirstChat(ChatBalanceTail):
    """Replay an exact archived chat prefix, then submit only the rejected turn."""

    invocation = _INVOCATION
    prior = None
    @staticmethod
    def normalize(request):
        return request

    def __init__(self, binding, recipe, image, upstream):
        benchmark, algorithm, harness = self.scope
        stop = f"{self.invocation}-{self.rejected_turn:04d}"
        self.source = Path(binding["directory"]).resolve()
        path = self.source / "manifest.json"
        old = _read(path)
        if (
            digest(path) != binding["manifest_sha256"]
            or old["image"] != image or old["upstream_commit"] != upstream
            or old["source"]["name"] != benchmark or old["algorithm"]["name"] != algorithm
            or old["harness"] != harness or old["model"] != "deepseek-flash"
            or old["runs_formal_eval"] is not False or old.get("first_source_call")
            or (self.source / "trust/selection.json").exists()
            or _read(self.source / "status.json")["status"] != "failed"
        ):
            raise ValueError("Expected a sealed developer interruption for the specified adapter")
        for key, value in recipe.items():
            if key != "first_source_call" and old.get(key) != value:
                raise ValueError(f"Continuation changed {key}")
        invocation = self.source / "invocations" / self.invocation
        self.inputs = _read(invocation / "input.json")
        process, result = (_read(invocation / name) for name in ("process.json", "result.json"))
        self.check_environment(self.source)
        if (
            signature(self.inputs) != result["input_sha256"] or process["returncode"] != 0
            or process["inference_calls"] != self.rejected_turn
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": self.rejected_turn}]
            or result["document"]["status"] != "error"
        ):
            raise ValueError("Expected the partial source invocation with no native verdict")
        database = self.source / "provider-chat/deepseek-debug.sqlite3"
        self.rejection = verified_http_interruption(database, stop, _ENDPOINT)
        if self.rejection["http_status"] != 402:
            raise ValueError("Expected the original balance interruption")
        self.replies = [(key, self.normalize(request), response, checksum)
                        for key, request, response, _, _, checksum in settled(
                            self.source, "chat", _ENDPOINT, witnessed_rejection=stop, rejected_state="http_error",
                        )]
        expected = [f"{self.invocation}-{i:04d}" for i in range(1, self.rejected_turn)]
        if [row[0] for row in self.replies] != expected:
            raise ValueError("Unexpected archived inference ordering")
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            (request,) = db.execute("SELECT request FROM calls WHERE call_id=?", (stop,)).fetchone()
        self.replies.append((stop, self.normalize(json.loads(request)), None, self.rejection["request_sha256"]))
        ledger = ledger_status(database.parent)
        self.request_count = len(ledger["calls"])
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.spent = settled_spend(self.source, self.request_count)
        self.per_call_output = old["budget"]["per_call_output"]
        self.position = 0

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)
