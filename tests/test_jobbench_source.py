import json
import shlex
import unittest

from trustrsi.integrations.flashrsi.jobbench_source import JobBenchTargetTail, _jobbench_request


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
