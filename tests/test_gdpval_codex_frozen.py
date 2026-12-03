"""Check that continuing a frozen arm preserves the observed tool calls."""

from copy import deepcopy
import unittest

from trustrsi.integrations.flashrsi.gdpval_codex_frozen import _verify_conversation


class GDPValArchivedConversationTests(unittest.TestCase):
    def test_rejects_missing_tool_results_and_changed_tool_arguments(self):
        prompt = {"role": "user", "content": "Read the frozen worksheet instructions."}
        tool = {"type": "function_call", "call_id": "read", "name": "read",
                "arguments": '{"path":"instructions.txt"}'}
        reply = {"type": "function_call_output", "call_id": "read", "output": "The frozen instructions."}
        response = {"object": "response", "model": "deepseek-flash", "status": "completed",
                    "id": "original-response", "output": [tool]}
        turns = [("first", {"input": [prompt]}, response)]
        continuation = {"input": deepcopy([prompt, tool, reply])}
        _verify_conversation(turns, continuation)
        with self.assertRaisesRegex(ValueError, "lost its paid reply or tool output"):
            _verify_conversation(turns, {"input": continuation["input"][:-1]})
        continuation["input"][1]["arguments"] = '{"path":"other.txt"}'
        with self.assertRaisesRegex(ValueError, "lost its paid reply or tool output"):
            _verify_conversation(turns, continuation)
