from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from trustrsi.evidence.failed_execution import archived_invalid_tool
from trustrsi.evidence.invocation_prefix import signature


class FailedExecutionTests(unittest.TestCase):
    def test_finished_source_requires_an_exact_successful_native_retry(self):
        endpoint = "https://api.deepseek.com/chat/completions"
        rejected = "source-000001-0001"
        retained = "source-000001-0002"
        request = {
            "model": "deepseek-flash",
            "messages": [{"role": "user", "content": "question"}],
        }
        reply = {
            "model": "deepseek-flash",
            "choices": [
                {"finish_reason": "stop", "message": {"content": "final answer"}},
            ],
        }
        truncated = {
            **reply,
            "choices": [{"finish_reason": "length", "message": {"content": "partial"}}],
        }
        spec = {
            "harness": "hermes",
            "source": {"name": "evoagentbench-reasoning-subset"},
        }
        call = {"call_id": rejected, "state": "invalid_response"}

        def hash_request(body):
            return sha256((endpoint + "\0" + body).encode()).hexdigest()

        with TemporaryDirectory() as work:
            source = Path(work)
            invocation = source / "invocations/source-000001"
            native = source / "trust/native/trajectories"
            provider = source / "provider-chat"
            for folder in (invocation, native, provider):
                folder.mkdir(parents=True)
            inputs = {"snapshot_id": "original", "prompt": "question"}
            document = {"status": "finished", "output": "final answer", "messages": []}
            for path, data in (
                (
                    source / "status.json",
                    {
                        "status": "failed",
                        "error": "Incomplete official inference receipts",
                    },
                ),
                (invocation / "input.json", inputs),
                (
                    invocation / "process.json",
                    {
                        "returncode": 0,
                        "inference_calls": 2,
                        "wire_errors": [{"error_type": "TransportError", "calls": 1}],
                    },
                ),
                (
                    invocation / "result.json",
                    {"input_sha256": signature(inputs), "document": document},
                ),
                (
                    native / "00001-baseline.json",
                    {
                        "trajectories": [
                            {**document, "messages": [{"snapshot_id": "original"}]},
                        ]
                    },
                ),
            ):
                path.write_text(json.dumps(data))
            ledger = provider / "deepseek-debug.sqlite3"
            body = json.dumps(request)
            with sqlite3.connect(ledger) as db:
                db.execute("CREATE TABLE settings (value TEXT)")
                db.execute(
                    "INSERT INTO settings VALUES (?)",
                    (json.dumps({"endpoint": endpoint}),),
                )
                db.execute(
                    "CREATE TABLE calls (call_id TEXT PRIMARY KEY, status TEXT, error TEXT, "
                    "request TEXT, response TEXT, request_hash TEXT)"
                )
                db.executemany(
                    "INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (
                            rejected,
                            "invalid_response",
                            "ValueError: Empty or truncated completion",
                            body,
                            json.dumps(truncated),
                            hash_request(body),
                        ),
                        (
                            retained,
                            "success",
                            None,
                            body,
                            json.dumps(reply),
                            hash_request(body),
                        ),
                    ],
                )
                db.commit()
                self.assertTrue(archived_invalid_tool(source, spec, ledger, call))
                other = json.dumps({**request, "messages": []})
                db.execute(
                    "UPDATE calls SET request=?, request_hash=? WHERE call_id=?",
                    (other, hash_request(other), retained),
                )
                db.commit()
                self.assertFalse(archived_invalid_tool(source, spec, ledger, call))
