import json
import unittest

from trustrsi.integrations.flashrsi.bfcl_receipts import _verify_rejected_tools


class BFCLReceiptTests(unittest.TestCase):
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
