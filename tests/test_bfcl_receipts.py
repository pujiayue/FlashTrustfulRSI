import json
import importlib.util
import re
import unittest

from trustrsi.integrations.flashrsi.bfcl_digest import compact_verified_quote
from trustrsi.integrations.flashrsi.bfcl_receipts import (
    _BEFORE_CALL_HINTS,
    _WITH_CALL_HINTS,
    _redacted_schema_rejections,
    _verify_codex_tool_rejections,
    _verify_rejected_tools,
    same_bfcl_runtime,
)


class BFCLReceiptTests(unittest.TestCase):
    def test_archived_runtime_equivalence_keeps_original_tool_bounds(self):
        fields = ("implementation_sha256", "bridge_sha256")
        original = {**dict(zip(fields, _BEFORE_CALL_HINTS, strict=True)), "max_calls_per_turn": 24}
        current = {**dict(zip(fields, _WITH_CALL_HINTS, strict=True)), "max_calls_per_turn": 24}
        self.assertTrue(same_bfcl_runtime(current, current))
        self.assertFalse(same_bfcl_runtime(original, current))
        self.assertTrue(same_bfcl_runtime(original, current, allow_without_hints=True))
        self.assertFalse(same_bfcl_runtime(original, {**current, "max_calls_per_turn": 25}, allow_without_hints=True))
        self.assertFalse(same_bfcl_runtime(original, {**current, "report_remaining_calls": True}, allow_without_hints=True))

    def test_codex_rejection_must_be_bound_to_the_returned_call_id(self):
        observed = {"type": "function_call_output", "call_id": "same-call",
                    "output": '{"error":{"message":"ValueError","type":"ftrsi_inference_error"}}'}
        calls = [
            ("one", {}, {"output": [{"type": "function_call", "call_id": "same-call"}]}),
            ("two", {"input": [observed]}, {}),
        ]
        errors = [{"calls": 1, "error_type": "ValueError"}]
        _verify_codex_tool_rejections(errors, calls)
        observed["call_id"] = "different-call"
        with self.assertRaisesRegex(ValueError, "Unverified BFCL tool error"):
            _verify_codex_tool_rejections(errors, calls)

    def test_redacted_errors_match_only_the_witnessed_bfcl_tool_shapes(self):
        command = """python /workspace/environment/tool.py bfcl_call '{"name":"unknown","arguments":{}}'"""
        relative = command.replace("/workspace/environment/tool.py", "environment/tool.py")
        for shell, count in (
            (command, 1), ("cd /workspace && " + relative, 1),
            ("cd /workspace && " + command, 1),
            ("cd /workspace && " + command.replace("/workspace/environment", "/other"), 0),
            (command + "; " + command, 2), (command + "; echo ---; " + command, 2),
            (command + "; echo ignored; " + command, 0), (command + " && " + command, 0),
        ):
            with self.subTest(shell=shell):
                tool = {"function": {"name": "exec", "arguments": json.dumps({"command": shell})}}
                self.assertEqual(_redacted_schema_rejections(tool, "Error: tool execution failed"), count)
                self.assertEqual(_redacted_schema_rejections(tool, "unrelated output"), 0)
        tool = {"function": {"name": "bash", "arguments": json.dumps({"command": command + " 2>&1"})}}
        self.assertEqual(_redacted_schema_rejections(tool, "Error: tool execution failed"), 0)
        self.assertEqual(_redacted_schema_rejections(tool, "Error: tool execution failed", shell="bash"), 1)
        relative = command.replace("/workspace/environment/tool.py", "tool.py")
        scoped = "cd /workspace/environment && " + relative + " && " + relative
        tool["function"]["arguments"] = json.dumps({"command": scoped, "description": "Native BFCL calls"})
        self.assertEqual(_redacted_schema_rejections(tool, "Error: tool execution failed", shell="bash"), 1)
        tool["function"]["arguments"] = json.dumps({"command": scoped.replace("bfcl_call", "bfcl_current", 1)})
        self.assertEqual(_redacted_schema_rejections(tool, "Error: tool execution failed", shell="bash"), 0)
        described = "cd /workspace/environment && python tool.py --describe bfcl_call; " + relative
        tool["function"]["arguments"] = json.dumps({"command": described})
        self.assertEqual(_redacted_schema_rejections(tool, "Error: tool execution failed", shell="bash"), 1)
        tool["function"]["arguments"] = json.dumps({"command": described.replace("--describe", "--list")})
        self.assertEqual(_redacted_schema_rejections(tool, "Error: tool execution failed", shell="bash"), 0)

    @unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'Native FlashRSI is required')
    def test_verified_argument_quote_requires_the_original_tool_and_value(self):
        arguments = {'amount': 19}
        trace = {'task_id': 'task1', 'trajectory': {'messages': [
            {'request': {'name': 'bfcl_call', 'arguments': {'function_name': 'submit', 'arguments': arguments}}},
            {'content': 'Observed wire value: {"amount":19}'},
        ]}}
        value = {'task_id': 'task1', 'lens': 'failure', 'evidence': [
            {'where': 'messages[0].request.arguments.arguments (bfcl_call submit)', 'quote': '{"amount": 19}'},
        ]}
        prompt = 'Task: task1; lens: failure; follow-up questions: []'
        objection = re.fullmatch(r'rejected (\d+)', 'rejected 0')

        def render_quote():
            return '<DIGEST>' + json.dumps(value) + '</DIGEST>'

        revised = compact_verified_quote(render_quote(), trace, prompt, objection)
        self.assertEqual(json.loads(revised[8:-9])['evidence'][0]['quote'], '{"amount":19}')
        value['evidence'][0]['quote'] = '{"amount": 8}'
        with self.assertRaisesRegex(ValueError, 'witnessed tool arguments'):
            compact_verified_quote(render_quote(), trace, prompt, objection)

    def test_only_observed_tool_errors_can_be_reused(self):
        failure = json.dumps(
            {"error": {"message": "ValueError", "type": "ftrsi_inference_error"}}
        )
        calls = [
            (
                "request-1",
                {},
                {"choices": [{"message": {"tool_calls": [{"id": "tool-1"}]}}]},
            ),
            (
                "request-2",
                {"messages": [{"role": "tool", "tool_call_id": "tool-1", "content": failure}]},
                {},
            ),
        ]
        errors = [{"calls": 1, "error_type": "ValueError"}]
        observation = calls[1][1]["messages"][0]
        for content in (failure, json.dumps({"output": failure})):
            with self.subTest(content=content):
                observation["content"] = content
                _verify_rejected_tools(errors, calls)

        observation["content"] = failure + "\n" + failure
        _verify_rejected_tools(errors * 2, calls)
        with self.assertRaisesRegex(ValueError, "Unverified BFCL runtime error"):
            _verify_rejected_tools(errors, calls)
        observation["content"] = failure

        for replacement in (
            {"tool_call_id": "other-tool"},
            {"content": "ValueError"},
            {"role": "user"},
        ):
            with self.subTest(replacement=replacement):
                calls[1][1]["messages"] = [{**observation, **replacement}]
                with self.assertRaisesRegex(ValueError, "Unverified BFCL runtime error"):
                    _verify_rejected_tools(errors, calls)
        with self.assertRaisesRegex(ValueError, "no following request"):
            _verify_rejected_tools(errors, calls[:1])

    def test_budget_tail_reconstructs_only_settled_tool_observations(self):
        from trustrsi.integrations.flashrsi.bfcl_source_budget import _after_tools

        call = {"id": "call-1", "index": 0, "type": "function",
                "function": {"name": "bash", "arguments": "{\"command\":\"ls\"}"}}
        reply = {"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": [call],
        }}]}
        outputs = {"call-1": {"ok": True, "tool": "bash", "output": "environment"}}
        request = {"messages": [{"role": "user", "content": "Check the environment"}]}
        resumed = _after_tools(request, reply, outputs)
        self.assertEqual(resumed["messages"][-1], {
            "role": "tool", "tool_call_id": "call-1", "content": "environment",
        })
        self.assertEqual(resumed["messages"][-2]["tool_calls"], [
            {key: value for key, value in call.items() if key != "index"},
        ])
        self.assertEqual(outputs, {})
