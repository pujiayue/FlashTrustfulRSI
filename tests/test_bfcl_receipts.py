import json
import importlib.util
import re
import unittest

from trustrsi.integrations.flashrsi.bfcl_digest import compact_verified_quote
from trustrsi.integrations.flashrsi.bfcl_receipts import _redacted_schema_rejections, _verify_rejected_tools


class BFCLReceiptTests(unittest.TestCase):
    def test_redacted_errors_match_only_the_witnessed_bfcl_tool_shapes(self):
        command = """python /workspace/environment/tool.py bfcl_call '{"name":"unknown","arguments":{}}'"""
        relative = command.replace("/workspace/environment/tool.py", "environment/tool.py")
        for shell, count in (
            (command, 1), ("cd /workspace && " + relative, 1),
            (command + "; " + command, 2), (command + "; echo ---; " + command, 2),
            (command + "; echo ignored; " + command, 0), (command + " && " + command, 0),
        ):
            with self.subTest(shell=shell):
                tool = {"function": {"name": "exec", "arguments": json.dumps({"command": shell})}}
                self.assertEqual(_redacted_schema_rejections(tool, "Error: tool execution failed"), count)
                self.assertEqual(_redacted_schema_rejections(tool, "unrelated output"), 0)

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
