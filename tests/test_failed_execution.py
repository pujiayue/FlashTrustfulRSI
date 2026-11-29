from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trustrsi.evidence.failed_execution import archived_invalid_tool
from trustrsi.evidence.invocation_prefix import signature


class FailedExecutionTests(unittest.TestCase):
    def test_a_truncated_last_crossover_child_cannot_be_the_selected_snapshot(self):
        spec = {"harness": "miniagent", "source": {"name": "evoagentbench-reasoning-subset"},
                "algorithm": {"name": "evoprompt", "max_steps": 1}}
        with TemporaryDirectory() as work:
            source = Path(work)
            invocation = source / "invocations/source-000002"
            traces = source / "trust/native/trajectories"
            invocation.mkdir(parents=True)
            traces.mkdir(parents=True)
            child = {"snapshot_id": "child", "editing": False}
            native = {"stop_reason": "llm_error: output limit", "messages": []}
            selection = {"native_policy_unchanged": True,
                         "snapshots": {"initial": {"id": "parent"}, "selected": {"id": "parent"}}}
            events = [{"kind": "child", "native_sequence": 2},
                      {"kind": "decision", "decision": {"kind": "generation"}},
                      {"kind": "decision", "decision": {"kind": "promote", "accepted": False}}]
            trajectory = {"snapshot_id": "child", "trajectories": [{
                "status": "error", "error_message": native["stop_reason"], "output": "",
                "messages": [{"snapshot_id": "child"}], "metrics": {"accuracy": 0.0}}]}
            documents = {
                source / "status.json": {"status": "failed", "error_type": "ValueError",
                                         "error": "Incomplete official inference receipts"},
                source / "trust/selection.json": selection,
                source / "trust/events.json": events,
                invocation / "input.json": child,
                invocation / "process.json": {"returncode": 0, "inference_calls": 1},
                invocation / "result.json": {"input_sha256": signature(child), "document": {"native_result": native}},
                traces / "00002-child.json": trajectory,
            }
            for path, document in documents.items():
                path.write_text(json.dumps(document))
            call = {"state": "invalid_response", "call_id": "source-000002-0001"}
            ledger = source / "provider-chat/deepseek-debug.sqlite3"
            choice = {"finish_reason": "length", "message": {}}
            receipt = "ValueError: Empty or truncated completion", {"model": "deepseek-flash"}, choice
            with patch("trustrsi.evidence.failed_execution.verified_invalid_chat_reply", return_value=receipt):
                self.assertTrue(archived_invalid_tool(source, spec, ledger, call))
                choice["finish_reason"] = "stop"
                self.assertFalse(archived_invalid_tool(source, spec, ledger, call))
                choice["finish_reason"] = "length"
                selection["snapshots"]["selected"] = {"id": "child"}
                (source / "trust/selection.json").write_text(json.dumps(selection))
                self.assertFalse(archived_invalid_tool(source, spec, ledger, call))

    def test_an_invalid_office_child_requires_its_native_rejection(self):
        spec = {"harness": "miniagent", "source": {"name": "officeqa_pro"}, "algorithm": {"name": "adas"}}
        call = {"call_id": "source-000002-0001", "state": "invalid_response"}
        with TemporaryDirectory() as work:
            source = Path(work)

            def write_fixture(path, data):
                destination = source / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(json.dumps(data))

            parent, candidate = {"id": "parent"}, {"id": "candidate"}
            selection = {"snapshots": {"initial": parent, "selected": parent}, "native_policy_unchanged": True}
            decision = {"kind": "admit", "parent_id": "parent", "candidate_id": "candidate", "accepted": False}
            invocation = "invocations/source-000002"
            inputs = {"snapshot_id": "candidate", "editing": False, "environment": {"task_id": "q"}}
            native = {"stop_reason": "llm_error: invalid tool", "messages": []}
            messages = [{"snapshot_id": "candidate"}, {"type": "OfficeQACorpus", "task_id": "q"}]
            row = {"status": "error", "output": "", "metrics": {"accuracy": 0.0}, "messages": messages,
                   "error_message": native["stop_reason"]}
            write_fixture("status.json", {"status": "failed", "error": "Incomplete official inference receipts"})
            write_fixture("trust/selection.json", selection)
            write_fixture("trust/events.json", [{"decision": decision}])
            write_fixture("trust/native/trajectories/00002-candidate.json",
                        {"snapshot_id": "candidate", "trajectories": [row]})
            write_fixture(f"{invocation}/input.json", inputs)
            write_fixture(f"{invocation}/result.json",
                        {"input_sha256": signature(inputs), "document": {"native_result": native}})
            write_fixture(f"{invocation}/process.json", {"returncode": 0, "inference_calls": 1})
            ledger = source / "provider-chat/deepseek-debug.sqlite3"
            with patch("trustrsi.evidence.failed_execution._undeclared_tool_reply", return_value=True):
                self.assertTrue(archived_invalid_tool(source, spec, ledger, call))
                write_fixture("trust/events.json", [{"decision": {**decision, "accepted": True}}])
                self.assertFalse(archived_invalid_tool(source, spec, ledger, call))
                write_fixture("trust/events.json", [{"decision": decision}])
                selection["snapshots"]["selected"] = candidate
                write_fixture("trust/selection.json", selection)
                self.assertFalse(archived_invalid_tool(source, spec, ledger, call))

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
