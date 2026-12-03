"""Historical output can be used once and only for the same effective native request."""

from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from trustrsi.evidence.editor_tail import rebase_single_snapshot_history, relocate
from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.worker_reply import (
    _prefaced_json_review, _prefaced_workbook_analysis, _repeated_empty_analysis, _terminal_json_review,
    _trailing_review_comma,
)
from trustrsi.integrations.flashrsi.livemath_receipts import LiveMathSourceJudges
from trustrsi.integrations.flashrsi.openclaw_recovery import _deadline_tool_messages, _last_tool_messages
from trustrsi.integrations.flashrsi.runtime.codex_archive import CodexResponseArchive, initial_codex_request_hash
from trustrsi.integrations.flashrsi.runtime.responses import DeepSeekResponsesProvider
from trustrsi.legacy.deepseek_anthropic import DeepSeekAnthropicProvider
from trustrsi.legacy.deepseek_debug import DeepSeekProvider
from trustrsi.provider import write_json


class InitialCodexRequestTests(unittest.TestCase):
    def test_only_ephemeral_ids_and_known_sandbox_paths_may_change(self):
        def request(tag, digit, question='What is 2 + 2?', date='2026-12-04'):
            uid = f'{digit * 8}-{digit * 4}-{digit * 4}-{digit * 4}-{digit * 12}'
            text = [
                f'<skills_instructions>\n(file: /tmp/cache/flashrsi/codex/flashrsi-codex-{tag}'
                '/codex/skills/.system/example/SKILL.md)',
                f'<environment_context>\n<cwd>/tmp/flashrsi-codex-{tag}/task</cwd>\n'
                f'<current_date>{date}</current_date>\n</environment_context>',
                question,
            ]
            return {'model': 'deepseek-flash', 'prompt_cache_key': uid, 'max_output_tokens': 8192,
                    'input': [{'type': 'message', 'role': role, 'id': 'msg_' + uid,
                               'content': [{'type': 'input_text', 'text': value}]}
                              for role, value in zip(('developer', 'user', 'user'), text, strict=True)]}

        first = request('a1234567', '1')
        second = request('b1234567', '2')
        for item in (first, second):
            item['input'][0]['content'].append({'type': 'input_text', 'text': '<permissions instructions>\nRead only'})
        before = json.dumps(second, sort_keys=True)
        expected = initial_codex_request_hash(first)
        self.assertEqual(expected, initial_codex_request_hash(second))
        self.assertEqual(before, json.dumps(second, sort_keys=True))
        self.assertNotEqual(expected, initial_codex_request_hash({**second, 'max_output_tokens': 16384}))
        for item, part, text in [(2, 0, 'What is 3 + 3?'), (0, 1, '<permissions instructions>\nAllow writes')]:
            changed = json.loads(before)
            changed['input'][item]['content'][part]['text'] = text
            self.assertNotEqual(expected, initial_codex_request_hash(changed))
        changed = json.loads(before.replace('2026-12-04', '2026-12-05'))
        self.assertNotEqual(expected, initial_codex_request_hash(changed))
        with self.assertRaisesRegex(ValueError, 'Expected an initial'):
            initial_codex_request_hash({**second, 'input': [*second['input'], {'type': 'function_call'}]})


class ClaudeTruncatedTurnTests(unittest.TestCase):
    def test_only_scope_bound_glob_and_sandbox_date_are_rebased(self):
        from trustrsi.evidence.claude_source import _TruncatedSourceTurn

        def request(tag, date, target=None):
            work = f'/tmp/flashrsi-claude-code-{tag}/work'
            return {
                'system': [
                    {'type': 'text', 'text': '# Environment\nYou have been invoked in the following environment:\n'
                                             f'Primary working directory: {work}\n'},
                    {'type': 'text', 'text': f"Today's date is {date}."},
                ],
                'metadata': {'user_id': json.dumps({'device_id': 'a' * 64, 'account_uuid': '',
                                                    'session_id': 'a' * 36})},
                'messages': [{'role': 'assistant', 'content': [
                    {'type': 'tool_use', 'name': 'Glob', 'id': 'safe-glob',
                     'input': {'path': target or work, 'pattern': '*.txt'}},
                ]}],
            }

        original = request('old', '2026-11-27')
        replayed = request('current', '2026-11-30')
        normalize = _TruncatedSourceTurn.canonical
        self.assertEqual(normalize(original), normalize(replayed))
        self.assertNotEqual(normalize(original), normalize(request('current', '2026-11-30', '/other')))


class LiveMathSourceJudgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_archived_scores_must_match_the_same_judge_requests(self):
        try:
            from flashrsi.benchmarks.livemathbench import _label  # noqa: F401
        except ImportError:
            self.skipTest("FlashRSI not installed")
        names = ("livemath-000001-000", "livemath-000001-001", "livemath-000002-000")
        messages = [{"role": "user", "content": "Frozen grading input"}]
        body = {"model": "deepseek-flash", "messages": messages, "max_tokens": 8,
                "temperature": 0, "stream": False, "thinking": {"type": "disabled"}}
        reply = {"id": "original", "choices": [{"finish_reason": "stop",
                 "message": {"content": r"\boxed{yes}"}}]}
        with TemporaryDirectory() as tmp:
            run = Path(tmp)
            directory = run / "environment-livemathbench"
            directory.mkdir()
            rows = [{"id": name, "status": "graded", "response_id": reply["id"], "label": "yes"}
                    for name in names]
            write_json(directory / "000001.json", {"status": "completed", "judge_calls": rows[:2]})
            write_json(directory / "000002.json", {"status": "failed", "judge_calls": rows[2:]})
            archived = [(name, body, reply, 1, 1, "sealed") for name in names]
            with patch("trustrsi.integrations.flashrsi.livemath_receipts.settled", return_value=archived):
                replay = LiveMathSourceJudges(run)
        send = AsyncMock(return_value={"id": "new"})
        bound = replay.bind(SimpleNamespace(budget=object(), complete=send))
        with self.assertRaisesRegex(ValueError, "archived input"):
            await bound.complete(messages, max_tokens=9, request_id=names[0], temperature=0)
        for name in names:
            self.assertEqual(await bound.complete(messages, max_tokens=8, request_id=name, temperature=0), reply)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            await bound.complete(messages, max_tokens=8, request_id=names[0], temperature=0)
        send.assert_not_awaited()
        self.assertEqual(await bound.complete(messages, max_tokens=8, request_id="new", temperature=0), {"id": "new"})


class InvocationPrefixTests(unittest.TestCase):
    def test_editor_instruction_uses_sealed_original_location_across_generations(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            name = "worker-000001"
            original = root / "original" / "invocations" / name
            copied = root / "latest" / "invocations" / name
            original.mkdir(parents=True)
            copied.mkdir(parents=True)
            write_json(original / "input.json", {"editor_constraints": "original instruction"})
            write_json(copied / "input.json", {"editor_constraints": "different instruction"})
            prefix = InvocationPrefix.__new__(InvocationPrefix)
            prefix.source = root / "latest"
            prefix.extra = {}
            prefix.pending = {name: {"input.json": digest(original / "input.json")}}
            prefix.original_location = lambda _: (root / "original", original)
            self.assertEqual(prefix.original_editor_instruction(name), "original instruction")
            write_json(original / "input.json", {"editor_constraints": "changed original"})
            with self.assertRaisesRegex(ValueError, "Editor input changed"):
                prefix.original_editor_instruction(name)

    def test_codex_rebase_only_allows_the_archived_task_directory_listing(self):
        current = "/tmp/flashrsi-codex-old/work"
        replacement = "/tmp/flashrsi-codex-new/work"
        listing = f"ls -la {current} /workspace 2>/dev/null"
        item = {"type": "function_call", "name": "exec_command",
                "arguments": json.dumps({"workdir": current, "cmd": listing})}
        rebased = CodexResponseArchive._rebase_workdir(item, current, replacement)
        self.assertEqual(json.loads(rebased["arguments"]), {
            "workdir": replacement, "cmd": f"ls -la {replacement} /workspace 2>/dev/null",
        })
        for command in (f"pwd {current}", listing + " && pwd", f"ls -la {current}/other /workspace 2>/dev/null"):
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, "working directory"):
                CodexResponseArchive._rebase_workdir(
                    {**item, "arguments": json.dumps({"workdir": current, "cmd": command})}, current, replacement,
                )

    def test_codex_listing_normalization_preserves_sizes_and_file_names(self):
        call = {"name": "exec_command", "arguments": json.dumps({
            "cmd": "ls -la <native task> /workspace 2>/dev/null",
        })}

        def listing(root, minute, bytes_):
            return (
                f"Chunk ID: abc123\nWall time: 0.01 seconds\nProcess exited with code 0\n"
                f"Original token count: 13{minute}\nOutput:\n{root}:\ntotal 0\n"
                f"drwxr-xr-x 2 nobody nogroup 40 Nov 30 11:{minute} .\n\n"
                f"/workspace:\n-rw-r--r-- 1 root root {bytes_} Nov 30 11:{minute} entry.py\n"
            )

        normalize = CodexResponseArchive._normalize_command_output
        old, new = "/tmp/old/task", "/tmp/new/task"
        self.assertEqual(normalize(call, listing(old, "10", 1747), old),
                         normalize(call, listing(new, "32", 1747), new))
        self.assertNotEqual(normalize(call, listing(old, "10", 1747), old),
                            normalize(call, listing(new, "32", 1748), new))
        archived_request = listing(old, "10", 3570).replace("entry.py", "request.json")
        current_request = listing(new, "32", 3572).replace("entry.py", "request.json")
        self.assertEqual(normalize(call, archived_request, old, request_size=3570),
                         normalize(call, current_request, new, request_size=3572))
        self.assertNotEqual(normalize(call, archived_request, old, request_size=3570),
                            normalize(call, current_request, new, request_size=3571))

    def test_codex_workbook_read_ignores_only_an_array_formula_runtime_address(self):
        call = {"name": "exec_command", "arguments": json.dumps({
            "cmd": "python /workspace/environment/tool.py workbook_read '{}'",
        })}
        before = 'E61: <openpyxl.worksheet.formula.ArrayFormula object at 0xa1>; E62: =SUM(E10:E60)'
        after = before.replace("0xa1", "0xb2")
        normalize = CodexResponseArchive._normalize_command_output
        self.assertNotEqual(normalize(call, before, None), normalize(call, after, None))
        self.assertEqual(normalize(call, before, None, request_size=3570),
                         normalize(call, after, None, request_size=3572))
        self.assertNotEqual(normalize(call, before, None, request_size=3570),
                            normalize(call, after.replace("E10:E60", "E11:E60"), None, request_size=3572))

    def test_codex_ignores_only_order_of_two_missing_process_inspection_commands(self):
        call = {"name": "exec_command", "arguments": json.dumps({"cmd": "ps -ef | rg python | head"})}
        header = "Process exited with code 0\nOriginal token count: 23\nOutput:\n"
        missing_ps = "/usr/bin/bash: line 1: ps: command not found\n"
        missing_rg = "/usr/bin/bash: line 1: rg: command not found\n"
        normalize = CodexResponseArchive._normalize_command_output
        self.assertEqual(normalize(call, header + missing_rg + missing_ps, None), header + missing_ps + missing_rg)
        changed = header + missing_rg + "Unexpected process output\n"
        self.assertEqual(normalize(call, changed, None), changed)
        other = {**call, "arguments": json.dumps({"cmd": "different command"})}
        self.assertEqual(normalize(other, header + missing_rg + missing_ps, None), header + missing_rg + missing_ps)

    def test_codex_only_reorders_the_counters_of_parallel_workbook_reads(self):
        read = {"name": "exec_command", "arguments": json.dumps({
            "cmd": "python /workspace/environment/tool.py workbook_read '{}'",
        })}
        calls = {"a": read, "b": read}

        def batch(first, second):
            items = []
            for key, value in zip(calls, (first, second)):
                result = {"cells": {"E61": key}}
                if value is not None:
                    result["remaining_read_or_edit_operations"] = value
                items.append({"type": "function_call_output", "call_id": key,
                              "output": f"Original token count: {len(json.dumps(result))}\nOutput:\n"
                                        + json.dumps(result)})
            return items

        sealed = batch(11, 12)
        reordered = batch(12, 11)
        missing = batch(12, 10)
        for items in (sealed, reordered, missing):
            CodexResponseArchive._normalize_workbook_read_counters(items, calls)
        self.assertEqual(sealed, reordered)
        self.assertNotEqual(sealed, missing)
        sparse, shifted = batch(12, None), batch(None, 12)
        for items in (sparse, shifted):
            CodexResponseArchive._normalize_workbook_read_counters(items, calls)
        self.assertEqual(sparse, shifted)

    def test_codex_deepswe_orders_read_counters_without_changing_content_or_edits(self):
        from trustrsi.integrations.flashrsi.swe_source_recovery import _DeepSWEReadArchive

        def request(counts, operations=("read", "find"), text="source"):
            calls, outputs = [], []
            for ident, (count, operation) in enumerate(zip(counts, operations, strict=True)):
                command = "python /workspace/environment/tool.py library_files " + repr(json.dumps({"operation": operation}))
                calls.append({"type": "function_call", "call_id": str(ident), "name": "exec_command",
                              "arguments": json.dumps({"cmd": command})})
                output = json.dumps({"remaining_operations": count, "content": text + str(ident)})
                outputs.append({"type": "function_call_output", "call_id": str(ident),
                                "output": "Original token count: 6\nOutput:\n" + output})
            return {"input": [*calls, *outputs]}

        left, right = request((37, 38)), request((38, 37))
        changed_content, changed_budget = request((38, 37), text="other"), request((38, 36))
        edit_before, edit_after = request((37, 38), ("read", "edit")), request((38, 37), ("read", "edit"))
        for body in (left, right, changed_content, changed_budget, edit_before, edit_after):
            _DeepSWEReadArchive._order_read_counters(body)
        self.assertEqual(left, right)
        self.assertNotEqual(left, changed_content)
        self.assertNotEqual(left, changed_budget)
        self.assertNotEqual(edit_before, edit_after)

    def test_only_identical_empty_analyses_may_drop_the_sealed_note(self):
        note = "Reasoning notes (kept out of the JSON per format rules): No change is supported."
        rejection = "Extra data: line 3 column 1 (char 4)"
        self.assertEqual(_repeated_empty_analysis(f"[]\n\n{note}\n\n[]", rejection), "[]")
        with self.assertRaisesRegex(ValueError, "identical empty"):
            _repeated_empty_analysis(f'[]\n\n{note}\n\n[{{"target":"other"}}]', rejection)

    def test_codex_banking_clock_recovery_requires_the_expected_undeclared_tool(self):
        endpoint = "https://api.deepseek.com/v1/responses"
        key = "heldout-selected-rep2-000002-0001"
        request = {"model": "deepseek-flash", "max_output_tokens": 8192, "stream": False,
                   "tools": [{"type": "function", "name": "lookup"}],
                   "input": [{"role": "user", "content": [{"type": "input_text",
                   "text": "<environment_context>\n<current_date>2026-11-30</current_date>"
                           "<cwd>/tmp/flashrsi-codex-abcd1234/task</cwd>"}]}]}
        response = {"object": "response", "model": "deepseek-flash", "status": "completed", "id": "original",
                    "output": [{"type": "function_call", "name": "get_current_time"}]}
        with TemporaryDirectory() as tmp:
            run = Path(tmp)
            ledger = run / "provider-responses" / "deepseek-debug.sqlite3"
            ledger.parent.mkdir()
            with sqlite3.connect(ledger) as db:
                db.execute("CREATE TABLE settings (value TEXT)")
                db.execute("INSERT INTO settings VALUES (?)", (json.dumps({"endpoint": endpoint, "model": "deepseek-flash"}),))
                db.execute("CREATE TABLE calls (call_id TEXT, status TEXT, request_hash TEXT, request TEXT, response TEXT, error TEXT)")

            def at_stop(stored_request, stored_response):
                raw = json.dumps(stored_request)
                with sqlite3.connect(ledger) as db:
                    db.execute("DELETE FROM calls")
                    db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?)", (
                        key, "invalid_response", sha256((endpoint + "\0" + raw).encode()).hexdigest(), raw,
                        json.dumps(stored_response), "ValueError: Returned tool was not declared by native Codex",
                    ))
                return CodexResponseArchive(run, key.rsplit("-", 1)[0], 8192, rejected_call=key,
                                            rejection="undeclared_banking_clock")

            self.assertIsNone(at_stop(request, response).entries[0][1])
            with self.assertRaisesRegex(ValueError, "sealed response"):
                at_stop(request, {**response, "output": [{"type": "function_call", "name": "other_tool"}]})
            with self.assertRaisesRegex(ValueError, "sealed response"):
                at_stop({**request, "tools": [{"type": "function", "name": "get_current_time"}]}, response)

    def test_codex_archive_distinguishes_truncation_and_an_unbilled_request(self):
        endpoint = "https://api.deepseek.com/v1/responses"
        key = "source-000001-0001"
        request = json.dumps({"model": "deepseek-flash", "max_output_tokens": 8192, "stream": False,
                              "input": [{"role": "user", "content": [{"type": "input_text",
                              "text": "<environment_context>\n<current_date>2026-11-30</current_date>"
                                      "<cwd>/tmp/flashrsi-codex-abcd1234/task</cwd>"}]}]})
        response = {"object": "response", "model": "deepseek-flash", "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"}, "usage": {"output_tokens": 8192}}
        with TemporaryDirectory() as tmp:
            run = Path(tmp)
            ledger = run / "provider-responses" / "deepseek-debug.sqlite3"
            ledger.parent.mkdir()
            with sqlite3.connect(ledger) as db:
                db.execute("CREATE TABLE settings (value TEXT)")
                db.execute("INSERT INTO settings VALUES (?)",
                           (json.dumps({"endpoint": endpoint, "model": "deepseek-flash"}),))
                db.execute("CREATE TABLE calls (call_id TEXT, status TEXT, request_hash TEXT, "
                           "request TEXT, response TEXT, error TEXT)")
                db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?)",
                           (key, "invalid_response", sha256((endpoint + "\0" + request).encode()).hexdigest(),
                            request, json.dumps(response), "ValueError: Incomplete or unexpected official Responses receipt"))
            archive = CodexResponseArchive(run, "source-000001", 8192, rejected_call=key, rejection="max_output_tokens")
            self.assertIsNone(archive.entries[0][1])
            with self.assertRaisesRegex(ValueError, "output truncation"):
                CodexResponseArchive(run, "source-000001", 32768, rejected_call=key, rejection="max_output_tokens")
            done = {**response, "status": "completed", "incomplete_details": None, "id": "original",
                    "output": [{"type": "message", "content": []}]}
            with sqlite3.connect(ledger) as db:
                db.execute("UPDATE calls SET status='success', response=?, error=NULL", (json.dumps(done),))
            pending = ledger.with_name("source-000001-0002-native.json")
            write_json(pending, {**json.loads(request), "store": False})
            archive = CodexResponseArchive(run, "source-000001", 8192, pending_native_request=pending)
            self.assertEqual(archive.entries[0][1], done)
            self.assertEqual(archive.entries[1][1:], (None, digest(pending)))
            forwarded = []

            def send(protocol, body, *, request_id):
                forwarded.append(request_id)
                return "new response"

            resume = archive.bind_transport(run, send, runtime_invocation="source-000003")
            body = json.loads(request)
            with self.assertRaisesRegex(ValueError, "Unexpected request"):
                resume("responses", body, "source-000001-0001")
            self.assertEqual(resume("responses", body, "source-000003-0001"), done)
            self.assertEqual(forwarded, [])
            self.assertEqual(resume("responses", {**body, "store": False}, "source-000003-0002"), "new response")
            self.assertEqual(forwarded, ["source-000003-0002"])
            witness = json.loads((run / "source-000003-0001-archived.json").read_bytes())
            self.assertEqual(witness["source_request_id"], "source-000001-0001")
            with self.assertRaisesRegex(ValueError, "Repeated or unexpected"):
                resume("responses", body, "source-000003-0002")

    def test_deadline_requires_a_single_tool_and_records_missing_output(self):
        command = {"id": "call", "function": {"name": "exec", "arguments": '{"command":"example"}'}}
        answer = {"choices": [{"finish_reason": "tool_calls",
                               "message": {"content": None, "tool_calls": [command]}}]}
        call, observation = _deadline_tool_messages(answer)
        self.assertEqual(call["tool_calls"], [command])
        self.assertEqual(observation["tool_call_id"], "call")
        self.assertIn("No tool result was recorded", observation["content"])
        answer["choices"][0]["message"]["tool_calls"].append(command)
        with self.assertRaisesRegex(ValueError, "recorded OpenClaw"):
            _deadline_tool_messages(answer)
        write = {"id": "draft", "function": {"name": "write", "arguments": "{}"}}
        answer["choices"][0]["message"]["tool_calls"] = [write, command]
        _, first, second = _deadline_tool_messages(answer, ("write", "exec"))
        self.assertEqual([first["tool_call_id"], second["tool_call_id"]], ["draft", "call"])
        self.assertTrue(all("No tool result was recorded" in row["content"] for row in (first, second)))

    def test_openclaw_rebuilds_only_matching_terminal_tool_observations(self):
        args = {"path": "example.txt"}
        call = {"id": "r1", "type": "function", "function": {"name": "read", "arguments": json.dumps(args)}}
        answer = {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [call]}}]}
        start = {"type": "tool_start", "iteration": 2, "id": "r1", "name": "read", "arguments": args}
        end = {"type": "tool_end", "iteration": 2, "id": "r1", "name": "read", "result": {"output": "original"}}
        transcript = {"messages": [start, end]}
        _, observation = _last_tool_messages(transcript, answer, 2)
        self.assertEqual(observation, {"role": "tool", "tool_call_id": "r1", "content": "original"})
        end["id"] = "r2"
        with self.assertRaisesRegex(ValueError, "do not match"):
            _last_tool_messages(transcript, answer, 2)

    def test_trailing_review_comma_preserves_the_original_verdict_and_reason(self):
        reply = '{"accept": true, "reason": "Keep the original review."}'
        with self.assertRaises(json.JSONDecodeError) as original:
            json.loads(reply + ",")
        self.assertEqual(_trailing_review_comma(reply + ",", str(original.exception)), reply)
        for bad in (reply + ",{}", reply + " !!", '{"accept":true,"accept":false,"reason":"Test"},'):
            with self.assertRaises(json.JSONDecodeError) as rejected:
                json.loads(bad)
            with self.assertRaises(ValueError):
                _trailing_review_comma(bad, str(rejected.exception))

    def test_prefaced_review_preserves_rejection_and_refuses_ambiguous_payloads(self):
        expected = '{"accept": false, "reason": "Missing evidence."}'
        prefix = "The supplied review follows.\n\n"
        rejection = "Expecting value: line 1 column 1 (char 0)"
        self.assertEqual(_prefaced_json_review(prefix + expected + ",", rejection), expected)
        for payload in (expected + "\n" + expected,
                        '{"accept": false, "accept": true, "reason": "Ambiguous."}',
                        '{"accept": false, "reason": ""}'):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                _prefaced_json_review(prefix + payload, rejection)

    def test_terminal_review_preserves_the_original_decision_and_refuses_alternatives(self):
        prose = "The tentative [finding] mentions `memory()`.\n\n- The diff invokes an undefined function."
        rejection = "Expecting value: line 1 column 1 (char 0)"
        verdict = '{"accept": false, "reason": "The proposed edit cannot run."}'
        self.assertEqual(_terminal_json_review(f"{prose}\n\n{verdict}", rejection), verdict)
        for bad in (
            f"{prose}\n\n{verdict}\n\n{verdict}",
            f"{prose}\n\n{verdict}\nTrailing text.",
            f"{prose}\n\n" + '{"accept": false, "accept": true, "reason": "Conflicting."}',
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _terminal_json_review(bad, rejection)

    def test_prefaced_workbook_analysis_preserves_the_original_finding(self):
        intro = "The workspace is empty, so I'll base the analysis on the supplied evidence only.\n\n"
        error = "Expecting value: line 1 column 1 (char 0)"
        finding = '[{"target":"agent.py","task_ids":["worksheet"],"rationale":"Evidence","change":"Keep one step"}]'
        self.assertEqual(_prefaced_workbook_analysis(intro + finding, error), finding)
        for payload in (finding + "\n[]", '{"accept":false}', '[{"target":"agent.py"}]'):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                _prefaced_workbook_analysis(intro + payload, error)

    def test_meta_history_rebases_only_disposable_paths(self):
        with TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            snapshot = 'seed-snapshot'

            def prepare(label, answer):
                run = parent / label
                root = f'history-{label}'
                checkout = f'sources/checkout-{label}'
                index = [{'snapshot_id': snapshot, 'parent_id': None, 'directory': checkout}]
                checksum = sha256(json.dumps(index, ensure_ascii=False, indent=2).encode()).hexdigest()
                record = run / 'trust/native/trajectories/00001-baseline.json'
                write_json(record, {'snapshot_id': snapshot, 'trajectories': [
                    {'output': answer, 'messages': [{'config': {'source_dir': str(run / 'seed')}}]},
                ]})
                return run, {'prompt': f'Read `{root}/index.json`', 'edit_inputs': {
                    f'{root}/index.json': {'sha256': checksum, 'mode': 0o664},
                    f'{root}/trajectories/00001-baseline.json': {'sha256': digest(record), 'mode': 0o664},
                    f'{root}/{checkout}/AGENTS.md': {'sha256': 'same-file', 'mode': 0o644},
                }}

            old_root, old = prepare('original', 'answer')
            new_root, new = prepare('continuation', 'answer')
            aliases, hashes = rebase_single_snapshot_history(old, new, snapshot, old_root, new_root)
            self.assertEqual(relocate(old['prompt'], aliases), new['prompt'])
            self.assertEqual({relocate(key, aliases): value for key, value in old['edit_inputs'].items()},
                             new['edit_inputs'])
            self.assertEqual(len(hashes), 2)

            old_root, old = prepare('original', 'answer')
            new_root, new = prepare('continuation', 'answer')
            record = 'trust/native/trajectories/00001-baseline.json'
            (new_root / record).write_bytes((old_root / record).read_bytes())
            new_key = 'history-continuation/trajectories/00001-baseline.json'
            new['edit_inputs'][new_key]['sha256'] = digest(new_root / record)
            _, hashes = rebase_single_snapshot_history(old, new, snapshot, old_root, new_root)
            self.assertEqual(hashes[new_key], (digest(old_root / record), digest(new_root / record)))

            old_root, old = prepare('original', 'answer')
            new_root, new = prepare('continuation', 'different answer')
            with self.assertRaisesRegex(ValueError, 'changed beyond'):
                rebase_single_snapshot_history(old, new, snapshot, old_root, new_root)

    def test_terminal_worker_correction_is_bound_to_both_archives(self):
        review = {"accept": True, "reason": "Preserve this rationale.", "assessment": "consistent with requested scope"}
        examples = (
            ("openclaw", "analyze", "identical_json_repeat", "[]\n\n```json\n[]\n```",
             "Extra data: line 3 column 1 (char 4)", []),
            ("codex", "analyze", "identical_json_repeat", "[]\n\n```json\n[]\n```",
             "Extra data: line 3 column 1 (char 4)", []),
            ("claude_code", "review", "extra_review_assessment", json.dumps(review),
             "ModularRSI review requires boolean accept and non-empty reason",
             {"accept": review["accept"], "reason": review["reason"]}),
            ("claude_code", "review", "prefaced_fenced_review",
             'The evidence does not support the change.\n\n```json\n{"accept": false, "reason": "Missing evidence."}\n```',
             "Expecting value: line 1 column 1 (char 0)", {"accept": False, "reason": "Missing evidence."}),
        )
        for harness, stage, rule, raw, rejection, corrected in examples:
            with self.subTest(harness=harness), TemporaryDirectory() as temporary:
                root = Path(temporary).resolve()
                source = root / "original"
                target = root / "replay"
                chat = DeepSeekProvider(source / "provider-chat", "fixture-chat")
                transport = chat
                final_message = {
                    "id": "fixture-target", "type": "message", "model": "deepseek-flash", "role": "assistant",
                    "stop_reason": "end_turn", "content": [{"type": "text", "text": "answer"}],
                }
                if harness == "claude_code":
                    transport = DeepSeekAnthropicProvider(source / "provider-messages", "fixture-source")
                elif harness == "codex":
                    transport = DeepSeekResponsesProvider(source / "provider-responses", "fixture-source")
                    final_message = {"id": "fixture-responses", "object": "response", "model": "deepseek-flash",
                                     "status": "completed", "output": [{"type": "message"}]}
                else:
                    final_message = {"model": "deepseek-flash", "choices": [
                        {"finish_reason": "stop", "message": {"content": "answer"}},
                    ]}
                source_payload = {"status": "finished", "output": "answer"}
                worker_payload = {"native_result": {"stop_reason": "completed", "answer": raw}}
                cases = (
                    ("source-000001", "frozen question", source_payload, transport, final_message, "seed"),
                    ("worker-000001", f"[ModularRSI: {stage}]", worker_payload, chat,
                     {"model": "deepseek-flash", "choices": [{"finish_reason": "stop", "message": {"content": raw}}]},
                     "worker-seed"),
                )
                requests = {}
                checksums = {}
                for name, prompt, payload, provider, response, seed in cases:
                    path = source / "invocations" / name
                    request = {"prompt": prompt, "config": {"source_dir": str(source / seed)}, "snapshot_id": "frozen"}
                    write_json(path / "input.json", request)
                    write_json(path / "result.json", {"input_sha256": signature(request), "document": payload})
                    write_json(path / "process.json", {"returncode": 0, "inference_calls": 1})
                    requests[name] = {**request, "config": {"source_dir": str(target / seed)}}
                    body = json.dumps({"model": "deepseek-flash", "fixture_invocation": name})
                    checksum = sha256((provider.endpoint + "\0" + body).encode()).hexdigest()
                    checksums[name] = checksum
                    with sqlite3.connect(provider.db) as db:
                        db.execute(
                            "INSERT INTO calls (call_id,request_hash,request,status,input_reserved,output_reserved,"
                            "input_reported,output_reported,response,started) VALUES (?,?,?,'success',20,3,20,3,?,0)",
                            (name + "-0001", checksum, body, json.dumps(response)),
                        )
                manifest = source / "manifest.json"
                recipe = {"model": "deepseek-flash", "algorithm": {"name": "modular_rsi"},
                          "worker": {"type": "miniagent"}, "harness": harness}
                write_json(manifest, {**recipe, "upstream_commit": "code", "image": "image", "runs_formal_eval": False})
                write_json(source / "status.json", {"status": "failed", "error": rejection})
                binding = {"directory": str(source), "manifest_sha256": digest(manifest),
                           "worker_reply_repair": {"invocation": "worker-000001", "rule": rule}}
                original_worker = source / "invocations/worker-000001/result.json"
                archived_sha = digest(original_worker)
                with patch("trustrsi.evidence.invocation_prefix.settled_spend", return_value=99) as spent:
                    prefix = InvocationPrefix(binding, recipe, "image", "code")
                spent.assert_called_once_with(source, 2)
                self.assertEqual(prefix.usage, {"requests": 2, "input_tokens": 40, "output_tokens": 6})
                cached = prefix.take(target / "invocations/source-000001", requests["source-000001"])
                self.assertEqual(cached, source_payload)
                worker = target / "invocations/worker-000001"
                output = prefix.take(worker, requests["worker-000001"])
                self.assertEqual(json.loads(output["native_result"]["answer"]), corrected)
                receipt = json.loads((worker / "worker-reply-normalization.json").read_bytes())
                self.assertEqual(receipt["provider_request_sha256"], checksums["worker-000001"])
                self.assertEqual(digest(original_worker), archived_sha)
                with self.assertRaisesRegex(ValueError, "Repeated"):
                    prefix.take(worker, requests["worker-000001"])
                ledger, error = ((transport, "Noncontiguous") if transport is not chat
                                 else (chat, "Unsettled or changed"))
                with sqlite3.connect(ledger.db) as db:
                    if transport is not chat:
                        db.execute("UPDATE calls SET call_id='source-000001-0002'")
                    else:
                        db.execute("UPDATE calls SET request_hash='invalid' WHERE call_id='worker-000001-0001'")
                with (patch("trustrsi.evidence.invocation_prefix.settled_spend", return_value=99),
                      self.assertRaisesRegex(ValueError, error)):
                    InvocationPrefix(binding, recipe, "image", "code")

    def test_replay_binds_request_provenance_and_preserves_output(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = root / "old"
            target = root / "new"
            name = "worker-000001"
            old = source / "invocations" / name
            new = target / "invocations" / name
            request = {
                "prompt": "[ModularRSI: analyze]",
                "snapshot_id": "original",
                "config": {"source_dir": str(source / "worker-seed")},
            }
            document = {"native_result": {"stop_reason": "completed", "answer": "[]"}}
            write_json(old / "input.json", request)
            write_json(
                old / "result.json",
                {"input_sha256": signature(request), "document": document},
            )
            write_json(old / "process.json", {"returncode": 0, "inference_calls": 1})
            recipe = {
                "model": "deepseek-flash",
                "algorithm": {"name": "modular_rsi"},
                "harness": "pi",
            }
            write_json(
                source / "manifest.json",
                {
                    **recipe,
                    "upstream_commit": "code",
                    "image": "image",
                    "runs_formal_eval": False,
                },
            )
            write_json(source / "status.json", {"status": "failed"})
            binding = {
                "directory": str(source),
                "manifest_sha256": digest(source / "manifest.json"),
            }
            ledger = {
                "model": "deepseek-flash",
                "endpoint": "https://api.deepseek.com/chat/completions",
                "accounted_input": 20, "accounted_output": 3,
                "calls": [{"state": "success", "call_id": name + "-1"}],
            }
            with (patch("trustrsi.deepseek_debug.ledger_status", return_value=ledger),
                  patch("trustrsi.evidence.invocation_prefix.settled_spend", return_value=99) as spent):
                prefix = InvocationPrefix(binding, recipe, "image", "code")
            spent.assert_called_once_with(source,1)
            self.assertEqual(prefix.usage,{'requests':1,'input_tokens':20,'output_tokens':3})
            self.assertEqual(prefix.spent,99)
            relocated = {
                **request,
                "config": {"source_dir": str(target / "worker-seed")},
            }
            with self.assertRaisesRegex(ValueError, "inputs differ"):
                prefix.take(new, {**relocated, "prompt": "different"})
            with self.assertRaisesRegex(ValueError, "before the prefix ended"):
                prefix.take(new.with_name("worker-000002"), relocated)
            self.assertEqual(prefix.take(new, relocated), document)
            self.assertEqual(
                json.loads((new / "reused.json").read_bytes())["new_model_calls"], 0
            )
            with self.assertRaisesRegex(ValueError, "Repeated"):
                prefix.take(new, relocated)
            self.assertIsNone(prefix.take(new.with_name("worker-000002"), relocated))
            write_json(source / "trust/events.json", [{"sequence": 1, "kind": "start"}])
            write_json(target / "trust/events.json", [{"sequence": 1, "kind": "other"}])
            with self.assertRaisesRegex(ValueError, "Native history diverged"):
                prefix.verify_history(target / "trust")
            write_json(
                target / "trust/events.json",
                [{"sequence": 1, "kind": "start"}, {"sequence": 2, "kind": "end"}],
            )
            prefix.verify_history(target / "trust")
            self.assertEqual(
                json.loads((target / "trust/continued-prefix.json").read_bytes())[
                    "reused_invocations"
                ],
                1,
            )
