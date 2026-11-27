"""Continue a settled MiniAgent editing session at its no-tools final response."""

import base64
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

from trustrsi.provider import write_json


class EditorFinalAnswer:
    remaining = 0  # Native MiniAgent skips the tool loop and enters its finalizer.

    def __init__(self, run, name, count):
        invocation = run / "invocations" / name
        original = json.loads((invocation / "input.json").read_bytes())
        document = json.loads((invocation / "result.json").read_bytes())["document"]
        native = document["native_result"]
        ledger = run / "provider-chat/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT request, response FROM calls WHERE status='success' AND call_id=?",
                (f"{name}-{count:04d}",),
            ).fetchone()
        if not row:
            raise ValueError("Missing terminal provider receipt")
        request, response = map(json.loads, row)
        choice = response["choices"][0]
        self.messages = request["messages"]
        self.files = document["edited_files"]
        if (
            not original["editing"]
            or native["stop_reason"] != "llm_error: model returned no final answer text"
            or native["turns"] != original["config"]["max_turns"]
            or native["messages"][-1] != {"role": "assistant", "content": ""}
            or native["messages"][-2] != self.messages[-1]
            or native["usage"][-1]["call_id"] != response["id"]
            or request["tool_choice"] != "none"
            or request.get("tools")
            or choice["finish_reason"] != "stop"
            or choice["message"].get("tool_calls")
            or "<｜｜DSML｜｜" not in (choice["message"].get("content") or "")
        ):
            raise ValueError("Expected a settled, rejected text-only final answer")
        self.receipt = {
            "source": str(invocation),
            "original_calls": count,
            "original_result_sha256": sha256(
                (invocation / "result.json").read_bytes()
            ).hexdigest(),
            "terminal_request_sha256": sha256(row[0].encode()).hexdigest(),
            "terminal_response_sha256": sha256(row[1].encode()).hexdigest(),
        }

    def restore(self, checkout):
        from trustrsi.legacy.native_container import apply_export

        apply_export(checkout, self.files)

    def bind(self, invoke, out):
        write_json(out / "continued-final.json", self.receipt)

        def final_only(protocol, body, request_id=None):
            if (
                protocol != "chat"
                or body.get("tools")
                or body.get("tool_choice") != "none"
                or body["messages"] != self.messages[:2] + self.messages[-1:]
            ):
                raise ValueError("Native finalizer differs from the recorded request")
            final = self.messages[-1]["content"] + (
                " End after the closing design tag. Do not append or quote tool markup, "
                "commands or a simulated tool invocation."
            )
            return invoke(
                protocol,
                {
                    **body,
                    "messages": self.messages[:-1]
                    + [{"role": "user", "content": final}],
                },
                request_id=request_id,
            )

        return final_only

    def verify_export(self, document):
        # The container's new baseline is the sealed post-edit filesystem.
        # Rebase its unchanged export onto the original, pre-edit checkout.
        expected = {}
        for name, row in self.files.items():
            checksum = row.get("unchanged_sha256")
            if checksum is None:
                checksum = sha256(
                    base64.b64decode(row["data"], validate=True)
                ).hexdigest()
            expected[name] = {"mode": row["mode"], "unchanged_sha256": checksum}
        if (
            document["edited_files"] != expected
            or document["native_result"]["turns"] != 0
        ):
            raise ValueError("Finalization must preserve the sealed editor filesystem")
        document["edited_files"] = self.files
