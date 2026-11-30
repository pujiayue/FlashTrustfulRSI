"""Resume a native MiniAgent worker stopped by a settled, first-request 402."""

from contextlib import closing
import json
import sqlite3

from .invocation_prefix import signature
from .provenance import digest
from .provider_receipts import verified_http_interruption
from trustrsi.provider import write_json


_CHAT = "https://api.deepseek.com/chat/completions"


class FirstWorkerBalanceBoundary:
    def __init__(self, source, worker):
        invocation = source / "invocations" / worker
        paths = tuple(invocation / name for name in ("input.json", "process.json", "result.json"))
        inputs, process, result = (json.loads(path.read_bytes()) for path in paths)
        document = result["document"]
        native = document["native_result"]
        files = inputs["edit_inputs"]
        exported = document["edited_files"]
        # The request had no answer and the original checkout is still intact.
        if (signature(inputs) != result["input_sha256"] or process["returncode"] != 0
                or process.get("wire_errors") or process["inference_calls"] != 1
                or not inputs["editing"] or native["turns"] != 1 or native["usage"]
                or "'message': 'TransportError'" not in native["stop_reason"]
                or files.keys() != exported.keys()
                or any(exported[name] != {"mode": state["mode"], "unchanged_sha256": state["sha256"]}
                       for name, state in files.items())):
            raise ValueError("Expected an unchanged worker checkout at the first provider request")
        self.balance_rejected_call = worker + "-0001"
        database = source / "provider-chat/deepseek-debug.sqlite3"
        rejection = verified_http_interruption(database, self.balance_rejected_call, _CHAT)
        if rejection["http_status"] != 402:
            raise ValueError("The sealed worker request did not return a balance error")
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            (request,) = db.execute("SELECT request FROM calls WHERE call_id=?",
                                    (self.balance_rejected_call,)).fetchone()
        self.request = json.loads(request)
        self.remaining = inputs["config"]["max_turns"]
        self.proof = {
            "source": str(source), "call_id": self.balance_rejected_call, **rejection,
            "native_files": {str(path.relative_to(source)): digest(path) for path in paths},
        }
        self.dispatched = False

    def bind(self, invoke, output):
        def resume(protocol, body, request_id=None):
            if request_id == self.balance_rejected_call or not self.dispatched:
                canonical = {"stream": False, "thinking": {"type": "disabled"}, **body}
                if (self.dispatched or protocol != "chat" or request_id != self.balance_rejected_call
                        or canonical != self.request):
                    raise ValueError("The worker did not reach its exact missing provider request")
                write_json(output / "continued-worker-402.json", self.proof)
                self.dispatched = True
            return invoke(protocol, body, request_id=request_id)

        return resume
