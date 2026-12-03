import json
import shlex
import unittest

from trustrsi.integrations.flashrsi.jobbench_audit import (
    JobBenchToolContractTail, _HERMES_PATH_PEEK, _HERMES_REQUEST_PEEK, _hermes_listing_request,
    _normalized_task_shell_receipt,
)
from trustrsi.integrations.flashrsi.jobbench_source import JobBenchTargetTail, _jobbench_request, rejected_hermes_tool


def request(checkout, *, time="19:01", command=None, submission="No files submitted."):
    if command is None:
        arguments = json.dumps({"command": "pwd; ls -la /workspace/output"})
        command = "python /workspace/environment/tool.py task_shell " + shlex.quote(arguments)
    return {
        "model": "deepseek-flash", "thinking": {"type": "disabled"}, "stream": False,
        "messages": [
            {"role": "system", "content": "\n".join(
                f"Instructions from: /tmp/checkout-{checkout}/{name}.md"
                for name in ("AGENTS", "SOUL")
            )},
            {"role": "assistant", "tool_calls": [{"id": "test-tool", "function": {
                "name": "bash", "arguments": json.dumps({"command": command}),
            }}]},
            {"role": "tool", "tool_call_id": "test-tool", "content": json.dumps({
                "output": f"total 4\ndrwxr-xr-x 2 root root 4096 Nov 29 {time} .\n",
                "submission_status": submission,
            })},
        ],
    }


class JobBenchTargetRecoveryTests(unittest.TestCase):
    def test_task_shell_receipt_keeps_png_size_and_does_not_hide_csv_changes(self):
        prefix = "cd /workspace && python environment/tool.py task_shell "
        def normalize(command, output):
            receipt = json.dumps({"output": json.dumps({"output": output, "exit_code": 0}), "exit_code": 0})
            return _normalized_task_shell_receipt(prefix + shlex.quote(json.dumps({"command": command})), receipt)

        command = "ls -la /tmp/*.png"
        older = "-rw-r--r-- 1 root root 1201 Nov 30 19:44 /tmp/attachment.png\n"
        newer = "-rw-r--r-- 1 root root 1201 Dec 3 21:00 /tmp/attachment.png\n"
        self.assertEqual(normalize(command, older), normalize(command, newer))
        self.assertNotEqual(normalize(command, older), normalize(command, newer.replace("1201", "1202")))
        self.assertIsNone(normalize("cat /workspace/output/deliverable.csv", "2026-12-03 21:02:04.005540\n"))
        clock = "import datetime; print(datetime.datetime.now())"
        stamp = "2026-12-03 21:02:04.005540\n"
        self.assertEqual(normalize(clock, stamp + "rows: 10\n"),
                         normalize(clock, stamp.replace("04.", "05.") + "rows: 10\n"))
        self.assertNotEqual(normalize(clock, stamp + "rows: 10\n"), normalize(clock, stamp + "rows: 11\n"))

    def test_hermes_comparison_keeps_task_output_and_only_rebases_verified_runtime_paths(self):
        def request(suffix, *, reorder=False, observed_dir=None, added=""):
            temporary = [f"checkout-{suffix}", f"flashrsi-hermes-{suffix}", f"flashrsi-hermes-shell-{suffix}"]
            if reorder:
                temporary[1], temporary[2] = temporary[2], temporary[1]
            source = f"/checkout/{suffix}"
            system = "\n".join((
                f"Active Hermes profile: default. Other profiles (if any) live under /tmp/checkout-{suffix}/profiles/<name>/",
                f"Current working directory: /tmp/flashrsi-hermes-{suffix}/work",
                f"Scratch directory: /tmp/flashrsi-hermes-shell-{suffix}/scratch",
            ))
            messages = [{"role": "system", "content": system}]
            for ident, command, output in (
                ("list", _HERMES_PATH_PEEK, "\n".join((*temporary, "submission.csv")) + "\n" + added),
                ("read", _HERMES_REQUEST_PEEK, f'    "source_dir": {json.dumps(observed_dir or source)},\n'),
            ):
                messages.extend((
                    {"role": "assistant", "tool_calls": [{"id": ident, "function": {
                        "name": "terminal", "arguments": json.dumps({"command": command}),
                    }}]},
                    {"role": "tool", "tool_call_id": ident, "content": json.dumps({"output": output, "exit_code": 0})},
                ))
            return _hermes_listing_request({"messages": messages}, 1, source)

        archived = request("aaaaaaaa")
        self.assertEqual(archived, request("bbbbbbbb", reorder=True))
        self.assertNotEqual(archived, request("bbbbbbbb", added="submission-changed.csv\n"))
        self.assertNotEqual(archived, request("bbbbbbbb", observed_dir="/other/source"))

    def test_only_unsubmitted_output_directory_timestamp_can_change(self):
        old = _jobbench_request(request("aaaaaaaa"))
        self.assertEqual(old, _jobbench_request(request("bbbbbbbb", time="19:02")))
        self.assertNotEqual(old, _jobbench_request(request("bbbbbbbb", submission="Report submitted.")))
        malformed = "python /workspace/environment/tool.py task_shell 'unfinished"
        self.assertNotEqual(
            _jobbench_request(request("aaaaaaaa", command=malformed)),
            _jobbench_request(request("bbbbbbbb", command=malformed, time="19:02")),
        )

    def test_differing_request_cannot_consume_an_archived_reply_or_call_provider(self):
        original_id = "source-000011-0001"
        original = {"id": "archived"}
        tail = JobBenchTargetTail({"config": {"source_dir": "/old"}}, [
            (original_id, request("aaaaaaaa"), original, None, None, "record-sha"),
        ])
        paid = []
        invoke = tail.bind(None, {"config": {"source_dir": "/new"}},
                           lambda protocol, body, *, request_id: paid.append(request_id))
        call = "source-000001-0001"
        with self.assertRaises(ValueError):
            invoke("chat", request("bbbbbbbb", submission="Report submitted."), request_id=call)
        self.assertFalse(tail.used)
        self.assertEqual(paid, [])
        self.assertEqual(invoke("chat", request("bbbbbbbb", time="19:02"), request_id=call), original)
        self.assertEqual(tail.replayed, [{"request": original_id, "sha256": "record-sha"}])
        self.assertTrue(tail.used)
        invoke("chat", {}, request_id="source-000001-0002")
        self.assertEqual(paid, ["source-000001-0002"])

    def test_restart_bills_only_the_unfinished_episode_and_preserves_its_input(self):
        payload = {"config": {"source_dir": "/old", "llm": {"max_tokens": 8192}},
                   "task_text": "Write a meeting summary."}
        tail = JobBenchTargetTail(payload, (), restart=True, output_cap=16384)
        paid = []

        def provider(protocol, request, *, request_id):
            paid.append((request_id, request))
            return {"id": "fresh"}

        with self.assertRaisesRegex(ValueError, "declared output cap"):
            tail.bind(None, payload, provider)
        rebuilt = {**payload, "config": {"source_dir": "/new", "llm": {"max_tokens": 16384}}}
        with self.assertRaisesRegex(ValueError, "target input changed"):
            tail.bind(None, {**rebuilt, "task_text": "Another task."}, provider)
        invoke = tail.bind(None, rebuilt, provider)
        with self.assertRaisesRegex(ValueError, "first request"):
            invoke("chat", {}, request_id="source-000001-0002")
        self.assertFalse(tail.used)
        self.assertEqual(paid, [])

        body = {"messages": [{"role": "user", "content": payload["task_text"]}]}
        self.assertEqual(invoke("chat", body, request_id="source-000001-0001"), {"id": "fresh"})
        self.assertTrue(tail.used)
        self.assertEqual(tail.replayed, [])
        self.assertEqual(paid[0][1]["messages"][:-1], body["messages"])
        self.assertIn("short pieces", paid[0][1]["messages"][-1]["content"])
        invoke("chat", body, request_id="source-000001-0002")
        self.assertEqual(paid[1], ("source-000001-0002", body))

    def test_hermes_retries_only_the_same_rejected_tool_boundary(self):
        invocation = "source-000001"

        def body(checkout, task, *, start="Wednesday, December 02, 2026"):
            messages = [
                {"role": "system", "content": "\n".join((
                    f"Active Hermes profile: default. Other profiles (if any) live under /tmp/checkout-{checkout}/profiles/<name>/",
                    f"Current working directory: /tmp/flashrsi-hermes-{checkout}/work",
                    f"Scratch directory: /tmp/flashrsi-hermes-shell-{checkout}/scratch",
                    f"Conversation started: {start} (UTC, UTC+00:00)",
                ))},
                {"role": "user", "content": task},
            ]
            return {"model": "deepseek-flash", "thinking": {"type": "disabled"}, "stream": False,
                    "messages": messages, "tools": [{"function": {"name": "terminal"}}]}

        original = body("aaaaaaaa", "Prepare a memo.")
        bad_tool = {"finish_reason": "tool_calls", "message": {"tool_calls": [{"function": {"name": "bash"}}]}}
        failure = "ValueError: Provider returned a tool outside the declared call contract"
        blocked = rejected_hermes_tool((failure, original, bad_tool))
        self.assertIs(blocked, original)
        self.assertIsNone(rejected_hermes_tool((
            failure, {**original, "tools": [{"function": {"name": "bash"}}]}, bad_tool,
        )))
        payload = {"config": {"source_dir": "/first"}, "prompt": "Prepare a memo."}
        requests = [("source-000007-0001", original, {"id": "archived"}, None, None, "archived-sha")]
        tail = JobBenchToolContractTail(payload, requests, blocked)
        paid = []

        def provider(protocol, request, *, request_id):
            paid.append((protocol, request, request_id))
            return {"id": "fresh"}

        runner = tail.bind(None, {**payload, "config": {"source_dir": "/next"}}, provider)
        rebuilt = body("bbbbbbbb", "Prepare a memo.", start="Thursday, December 03, 2026")
        self.assertEqual(runner("chat", rebuilt, request_id=f"{invocation}-0001"), {"id": "archived"})
        with self.assertRaisesRegex(ValueError, "differs at the rejected tool boundary"):
            runner("chat", body("bbbbbbbb", "A different assignment."), request_id=f"{invocation}-0002")
        self.assertEqual(paid, [])
        self.assertFalse(tail.dispatched)
        self.assertEqual(runner("chat", rebuilt, request_id=f"{invocation}-0002"), {"id": "fresh"})
        self.assertIn("Wednesday, December 02, 2026", paid[0][1]["messages"][0]["content"])
        self.assertEqual(paid[0][1]["messages"][1:-1], rebuilt["messages"][1:])
        self.assertIn("declared tools", paid[0][1]["messages"][-1]["content"])
        self.assertEqual(paid[0][1]["tools"], rebuilt["tools"])
        with self.assertRaisesRegex(ValueError, "Cannot repeat"):
            runner("chat", rebuilt, request_id=f"{invocation}-0002")
        self.assertEqual(len(paid), 1)

        rejected = {"finish_reason": "tool_calls", "message": {
            "tool_calls": [{"function": {"name": "build_csv_placeholder"}}],
        }}
        self.assertIsNone(rejected_hermes_tool((failure, original, rejected)))
        self.assertIs(rejected_hermes_tool(
            (failure, original, rejected), expected_name="build_csv_placeholder",
        ), original)
        role = "heldout-selected-rep2"
        holdout = JobBenchToolContractTail(payload, requests, original, role=role)
        invoke = holdout.bind(None, payload, provider)
        self.assertEqual(invoke("chat", rebuilt, request_id=f"{role}-000001-0001"), {"id": "archived"})
        with self.assertRaisesRegex(ValueError, "Unexpected first"):
            invoke("chat", rebuilt, request_id=f"{role}-000001-0003")
        self.assertFalse(holdout.dispatched)
        self.assertEqual(invoke("chat", rebuilt, request_id=f"{role}-000001-0002"), {"id": "fresh"})
        self.assertEqual(paid[-1][2], holdout.next_request)
