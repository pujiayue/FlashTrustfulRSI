from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from trustrsi.evidence.provider_receipts import (
    official_provider_counts,
    settled,
    settled_call_seconds,
    verified_http_interruption,
    verified_output_limits,
    verified_responses_output_limit,
)
from trustrsi.integrations.flashrsi.balance_source import ChatBalanceTail
from trustrsi.integrations.flashrsi.browseplus_codex_audit import _native_retry_receipt
from trustrsi.integrations.flashrsi.deepsearch_audit import PublicChatAuditTail
from trustrsi.integrations.flashrsi.gdpval_openclaw_audit import GDPValOpenClawAuditTail
from trustrsi.integrations.flashrsi.jobbench_audit import _jobbench_opencode_request
from trustrsi.integrations.flashrsi.jobbench_codex_source import _JobBenchSecondSourceArchive, _READ_INPUT
from trustrsi.integrations.flashrsi.officeqa_mini_archive import _verify_malformed_reply


class ProviderReceiptTests(unittest.TestCase):
    def test_settled_duration_excludes_pending_and_invalid_timestamps(self):
        with TemporaryDirectory() as folder:
            ledger = Path(folder) / "ledger.sqlite3"
            with sqlite3.connect(ledger) as db:
                db.execute("CREATE TABLE calls (call_id TEXT, status TEXT, started REAL, finished REAL)")
                db.executemany("INSERT INTO calls VALUES (?,?,?,?)", [
                    ("late", "success", 100.25, 352.75),
                    ("pending", "pending", 100.25, None),
                    ("bad_clock", "success", 100.25, 90.0),
                ])
            self.assertEqual(settled_call_seconds(ledger, "late"), 252.5)
            for absent in ("missing", "pending", "bad_clock"):
                with self.subTest(call=absent), self.assertRaisesRegex(ValueError, "invalid timing"):
                    settled_call_seconds(ledger, absent)

    def test_public_rate_limit_retry_preserves_the_request_and_rejects_duplicate_dispatch(self):
        invocation = "heldout-selected-rep2-000001"
        inputs = {"config": {"source_dir": "/old/seed"}}
        current = {"config": {"source_dir": "/new/seed"}}
        body = {"messages": [{"role": "user", "content": "Public research task"}]}
        exact = {"stream": False, "thinking": {"type": "disabled"}, **body}
        prior = [(invocation + "-0001", exact, {"reply": "saved"}, 1, 1, "archived")]
        receipt = {"call_id": invocation + "-0002", "http_status": 429, "error_type": "rate_limit_error"}
        with self.assertRaisesRegex(ValueError, "settled rate-limit rejection"):
            PublicChatAuditTail("heldout-selected-rep2", invocation, inputs, prior, {**receipt, "http_status": 402},
                                exact, operations=[], benchmark="widesearch", retry_rate_limit=True)
        tail = PublicChatAuditTail("heldout-selected-rep2", invocation, inputs, prior, receipt, exact,
                                   operations=[], benchmark="widesearch", retry_rate_limit=True)
        invoke = Mock(return_value={"reply": "new"})
        bound = tail.bind(Path(invocation), current, invoke)
        self.assertEqual(bound("chat", body, invocation + "-0001"), {"reply": "saved"})
        invoke.assert_not_called()
        with self.assertRaisesRegex(ValueError, "first missing public research request changed"):
            bound("chat", {"messages": []}, invocation + "-0002")
        self.assertEqual(bound("chat", body, invocation + "-0002"), {"reply": "new"})
        invoke.assert_called_once_with("chat", body, request_id=invocation + "-0002")
        with self.assertRaisesRegex(ValueError, "Unexpected inference"):
            bound("chat", body, invocation + "-0002")
        self.assertEqual(bound("chat", body, invocation + "-0003"), {"reply": "new"})
        self.assertTrue(tail.used)

    def test_gdpval_openclaw_only_dispatches_the_pending_answer_from_its_original_context(self):
        body = {"messages": [{"role": "user", "content": "Write the requested Word brief."}]}
        canonical = {"stream": False, "thinking": {"type": "disabled"}, **body}
        call = {"id": "original-tool", "function": {"name": "read", "arguments": '{"path":"draft.txt"}'}}
        answer = {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [call]}}]}
        doc = {"messages": [
            {"type": "tool_start", "iteration": 0, "id": "original-tool", "name": "read",
             "arguments": {"path": "draft.txt"}},
            {"type": "tool_end", "iteration": 0, "id": "original-tool", "name": "read", "result": {"output": "Draft"}},
        ]}
        inputs = {"config": {"source_dir": "/original/seed"}, "snapshot_id": "chosen"}
        changed_root = {**inputs, "config": {"source_dir": "/resumed/seed"}}
        tail = GDPValOpenClawAuditTail(inputs, doc, [("original-0001", canonical, answer, 1, 1, "digest")])
        invoke = Mock(return_value={"answer": "Word deliverable"})
        with TemporaryDirectory() as folder:
            directory = Path(folder) / tail.invocation
            finish = tail.bind(directory, changed_root, invoke)
            first = tail.invocation + "-0001"
            with self.assertRaisesRegex(ValueError, "sealed first request"):
                finish("chat", {"messages": [{"role": "user", "content": "Changed task"}]}, first)
            invoke.assert_not_called()
            self.assertEqual(finish("chat", body, first), {"answer": "Word deliverable"})
            _, rebuilt = invoke.call_args.args
            self.assertEqual(invoke.call_args.kwargs["request_id"], tail.invocation + "-0002")
            self.assertEqual(rebuilt["tool_choice"], "none")
            self.assertEqual(rebuilt["messages"][-2],
                             {"role": "tool", "tool_call_id": "original-tool", "content": "Draft"})
            with self.assertRaisesRegex(ValueError, "sealed first request"):
                finish("chat", body, first)
            invoke.assert_called_once()

    def test_jobbench_opencode_replay_only_ignores_runtime_metadata(self):
        payload = {"prompt": "Extract the requested values."}
        command = "ls -la /workspace"
        bound_size = len(json.dumps(payload, ensure_ascii=False, indent=2).encode())

        def request(session, timestamp, prompt=payload["prompt"], size=bound_size):
            system = f"Instructions from: /tmp/checkout-{session}/AGENTS.md\n"
            system += f"Instructions from: /tmp/checkout-{session}/SOUL.md"
            return {"messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
                {"role": "assistant", "tool_calls": [{"id": "list", "function": {
                    "name": "bash", "arguments": json.dumps({"command": command}),
                }}]},
                {"role": "tool", "tool_call_id": "list",
                 "content": f"total 4\n-rw-r--r-- 1 root root {size} {timestamp} request.json\n"},
            ]}

        old = _jobbench_opencode_request(request("original", "Nov 30 19:31"), payload)
        self.assertEqual(_jobbench_opencode_request(request("resumed0", "Dec 03 20:12"), payload), old)
        changed_prompt = request("resumed0", "Dec 03 20:12", prompt="Use a different task.")
        self.assertNotEqual(_jobbench_opencode_request(changed_prompt, payload), old)
        wrong_size = request("resumed0", "Dec 03 20:12", size=bound_size + 1)
        self.assertNotEqual(_jobbench_opencode_request(wrong_size, payload), old)

    def test_officeqa_source_witness_requires_malformed_unexecuted_search(self):
        request = {"tools": [{"function": {"name": "corpus_search"}}]}
        arguments = '{"query"'
        tool = {"id": "original", "function": {"name": "corpus_search", "arguments": arguments}}
        answer = {"finish_reason": "tool_calls", "message": {"tool_calls": [tool]}}
        with self.assertRaises(json.JSONDecodeError) as caught:
            json.loads(arguments)
        error = f"JSONDecodeError: {caught.exception}"
        with patch("trustrsi.integrations.flashrsi.officeqa_mini_archive.verified_invalid_chat_reply",
                   return_value=(error, request, answer)):
            self.assertEqual(_verify_malformed_reply(Path("/unused")), (request, "original"))
            tool["function"]["arguments"] = '{"query": "document"}'
            with self.assertRaisesRegex(ValueError, "Expected malformed tool arguments"):
                _verify_malformed_reply(Path("/unused"))

    def test_jobbench_input_normalization_preserves_task_and_executable_contents(self):
        archive = object.__new__(_JobBenchSecondSourceArchive)
        archive.original_task_root = "/original/task"
        original = {"prompt": "Frozen task", "config": {"source_dir": "/original/seed"}}
        observed = {"prompt": "Frozen task", "config": {"source_dir": "/resumed/seed"}}
        archive.native_inputs = observed, original
        call = {"name": "exec_command", "arguments": json.dumps({"cmd": _READ_INPUT})}

        def receipt(document, entry="print('existing entrypoint')"):
            return "\n---\n".join(("listing", entry, json.dumps(document)))

        expected = archive._normalize_command_output(call, receipt(original), "/original/task")
        self.assertEqual(archive._normalize_command_output(call, receipt(observed), "/resumed/task"), expected)
        self.assertNotEqual(
            archive._normalize_command_output(call, receipt(observed, "print('changed entrypoint')"), "/resumed/task"),
            expected,
        )
        tampered = {**observed, "prompt": "Different task"}
        with self.assertRaisesRegex(ValueError, "different native task input"):
            archive._normalize_command_output(call, receipt(tampered), "/resumed/task")

    def test_balance_replay_rebases_the_invocation_but_never_resubmits_a_settled_reply(self):
        body = {"model": "deepseek-flash", "max_tokens": 64,
                "messages": [{"role": "user", "content": "Original task"}]}
        canonical = {"stream": False, "thinking": {"type": "disabled"}, **body}
        saved = {"archive": "first reply"}
        with TemporaryDirectory() as work:
            original = Path(work) / "original"
            resumed = Path(work) / "resumed"
            output = resumed / "invocations" / "source-000001"
            output.mkdir(parents=True)
            tail = ChatBalanceTail()
            tail.source = original
            tail.inputs = {"config": {"source_dir": str(original / "seed")}, "prompt": "Original task"}
            tail.replies = [("source-000003-0001", canonical, saved, "hash1"),
                            ("source-000003-0002", canonical, None, "hash2")]
            tail.per_call_output = 64
            tail.position = 0
            tail.normalize = lambda request: request
            invoke = Mock(return_value={"reply": "new"})
            call = tail.bind(output, {**tail.inputs, "config": {"source_dir": str(resumed / "seed")}}, invoke)
            with self.assertRaisesRegex(ValueError, "sealed receipt"):
                call("chat", body, "source-000003-0001")
            self.assertEqual(call("chat", body, "source-000001-0001"), saved)
            invoke.assert_not_called()
            changed = {**body, "messages": [{"role": "user", "content": "Changed task"}]}
            with self.assertRaisesRegex(ValueError, "sealed receipt"):
                call("chat", changed, "source-000001-0002")
            self.assertEqual(call("chat", body, "source-000001-0002"), {"reply": "new"})
            self.assertTrue(tail.used)
            with self.assertRaisesRegex(ValueError, "Repeated archived"):
                call("chat", body, "source-000001-0002")
            invoke.assert_called_once_with("chat", body, request_id="source-000001-0002")
            witness = json.loads((output / "source-000001-0001-archived.json").read_bytes())
            self.assertEqual(witness["original_call_id"], "source-000003-0001")
            self.assertTrue(witness["reused_model_reply"])

    def test_http_stop_requires_an_exact_official_interruption_receipt(self):
        endpoint = "https://api.deepseek.com/chat/completions"
        body = json.dumps({"model": "deepseek-flash"})
        checksum = sha256((endpoint + "\0" + body).encode()).hexdigest()
        response = {
            "http_status": 402, "truncated": False,
            "error_body": json.dumps({"error": {"type": "insufficient_balance_error"}}),
        }
        with TemporaryDirectory() as work:
            database = Path(work) / "ledger.sqlite3"
            with sqlite3.connect(database) as db:
                db.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO settings VALUES (1,?)",
                           (json.dumps({"endpoint": endpoint, "model": "deepseek-flash"}),))
                db.execute("CREATE TABLE calls (call_id TEXT, status TEXT, request TEXT, "
                           "response TEXT, request_hash TEXT)")
                db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?)",
                           ("one", "http_error", body, json.dumps(response), checksum))
                db.commit()
                self.assertEqual(verified_http_interruption(database, "one", endpoint), {
                    "http_status": 402, "error_type": "insufficient_balance_error",
                    "request_sha256": checksum,
                })
                service = {**response, "http_status": 503,
                           "error_body": json.dumps({"error": {"type": "service_unavailable_error"}})}
                db.execute("UPDATE calls SET response=?", (json.dumps(service),))
                db.commit()
                self.assertEqual(verified_http_interruption(database, "one", endpoint)["http_status"], 503)
                db.execute("UPDATE calls SET response=?", (json.dumps({**response, "http_status": 400}),))
                db.commit()
                with self.assertRaises(ValueError):
                    verified_http_interruption(database, "one", endpoint)

    def test_replay_skips_only_the_witnessed_invalid_response(self):
        endpoint = "https://api.deepseek.com/chat/completions"
        message = json.dumps({"model": "deepseek-flash"})
        checksum = sha256((endpoint + "\0" + message).encode()).hexdigest()
        with TemporaryDirectory() as work:
            run = Path(work)
            directory = run / "provider-chat"
            directory.mkdir()
            with sqlite3.connect(directory / "deepseek-debug.sqlite3") as db:
                db.execute("CREATE TABLE settings (value TEXT)")
                db.execute(
                    "INSERT INTO settings VALUES (?)",
                    (json.dumps({"endpoint": endpoint}),),
                )
                db.execute(
                    "CREATE TABLE calls (call_id TEXT PRIMARY KEY, status TEXT, request_hash TEXT,"
                    " request TEXT, response TEXT, input_reported INTEGER, output_reported INTEGER)"
                )
                db.executemany(
                    "INSERT INTO calls VALUES (?, ?, ?, ?, ?, 1, 1)",
                    [
                        ("one", "success", checksum, message, message),
                        ("two", "invalid_response", checksum, message, message),
                    ],
                )
                db.commit()
                kept = list(settled(run, "chat", endpoint, witnessed_rejection="two"))
                self.assertEqual([row[0] for row in kept], ["one"])
                db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, 1, 1)",
                           ("later-but-sorts-first", "invalid_response", checksum, message, message))
                db.commit()
                prefix = list(settled(run, "chat", endpoint, witnessed_rejection="two", through_rejection=True))
                self.assertEqual([row[0] for row in prefix], ["one"])
                with self.assertRaises(ValueError):
                    list(settled(run, "chat", endpoint, witnessed_rejection="two"))
                both = ("two", "later-but-sorts-first")
                complete = list(settled(run, "chat", endpoint, witnessed_rejection=both))
                self.assertEqual([row[0] for row in complete], ["one"])
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    list(settled(run, "chat", endpoint, witnessed_rejection=both, through_rejection=True))
                db.execute("DELETE FROM calls WHERE call_id='later-but-sorts-first'")
                db.commit()
                for unrelated in (None, "one"):
                    with (
                        self.subTest(unrelated=unrelated),
                        self.assertRaises(ValueError),
                    ):
                        list(
                            settled(
                                run, "chat", endpoint, witnessed_rejection=unrelated
                            )
                        )

                db.execute("UPDATE calls SET status='pending' WHERE call_id='two'")
                db.commit()
                with self.assertRaises(ValueError):
                    list(settled(run, "chat", endpoint, witnessed_rejection="two"))

    def test_responses_output_limit_is_bound_to_request_model_and_cap(self):
        endpoint = "https://api.deepseek.com/v1/responses"
        invocation = "heldout-selected-000001"
        rejected = f"{invocation}-0006"
        request = json.dumps({"model": "deepseek-flash", "max_output_tokens": 32768})
        checksum = sha256((endpoint + "\0" + request).encode()).hexdigest()
        response = json.dumps({
            "object": "response", "model": "deepseek-flash", "status": "incomplete",
            "error": None, "incomplete_details": {"reason": "max_output_tokens"},
            "usage": {"output_tokens": 32768},
        })
        with TemporaryDirectory() as work:
            database = Path(work) / "ledger.sqlite3"
            with sqlite3.connect(database) as db:
                db.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO settings VALUES (1,?)", (json.dumps({
                    "endpoint": endpoint, "model": "deepseek-flash", "schema": 1,
                }),))
                db.execute("CREATE TABLE calls (call_id TEXT, status TEXT, error TEXT, request TEXT, "
                           "response TEXT, request_hash TEXT)")
                db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?)", (
                    rejected, "invalid_response",
                    "ValueError: Incomplete or unexpected official Responses receipt",
                    request, response, checksum,
                ))
                db.commit()
            self.assertEqual(
                verified_responses_output_limit(database, rejected, endpoint, 32768),
                {"call_id": rejected, "state": "invalid_response",
                 "request_sha256": checksum, "output_tokens": 32768},
            )
            with self.assertRaises(ValueError):
                verified_responses_output_limit(database, rejected, endpoint, 16384)
            with sqlite3.connect(database) as db:
                db.executemany("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?)", [
                    (f"{invocation}-{i:04d}", "success", None, request, None, checksum) for i in range(7, 12)
                ])
            self.assertEqual(_native_retry_receipt(database, invocation, 32768, 11)["final_call"],
                             f"{invocation}-0011")
            with sqlite3.connect(database) as db:
                db.execute("UPDATE calls SET request=? WHERE call_id=?",
                           (json.dumps({"model": "deepseek-flash", "max_output_tokens": 42}),
                            f"{invocation}-0008"))
            with self.assertRaisesRegex(ValueError, "identical sealed request"):
                _native_retry_receipt(database, invocation, 32768, 11)

    def test_output_limit_diagnostics_ignore_other_terminal_replies(self):
        endpoint = "https://api.deepseek.com/chat/completions"
        request = json.dumps({"model": "deepseek-flash", "max_tokens": 16384})
        checksum = sha256((endpoint + "\0" + request).encode()).hexdigest()
        with TemporaryDirectory() as work:
            root = Path(work)
            database = root / "provider-chat" / "deepseek-debug.sqlite3"
            database.parent.mkdir()
            with sqlite3.connect(database) as db:
                db.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO settings VALUES (1,?)", (
                    json.dumps({"endpoint": endpoint, "model": "deepseek-flash"}),))
                db.execute("CREATE TABLE calls (call_id TEXT, status TEXT, error TEXT, request TEXT, "
                           "response TEXT, request_hash TEXT)")
                for name, finish, seal in (("truncated", "length", checksum), ("complete", "stop", checksum),
                                           ("tampered", "length", "wrong")):
                    answer = {"model": "deepseek-flash", "choices": [
                        {"finish_reason": finish, "message": {"content": ""}}]}
                    db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?)",
                               (name, "invalid_response", "ValueError: Empty or truncated completion",
                                request, json.dumps(answer), seal))
            self.assertEqual(list(verified_output_limits(official_provider_counts(root))), [
                {"provider": "provider-chat", "call_id": "truncated", "max_output_tokens": 16384,
                 "request_sha256": checksum},
            ])
