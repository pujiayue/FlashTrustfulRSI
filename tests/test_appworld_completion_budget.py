import json
import unittest
from unittest.mock import patch

from trustrsi.integrations.flashrsi.appworld import AppWorldTools
from trustrsi.integrations.flashrsi.appworld_receipts import _appworld_tool_failure_counts


class AppWorldBudgetTests(unittest.TestCase):
    @patch("trustrsi.integrations.flashrsi.appworld._docker", return_value=b'{"done":true}')
    def test_last_interaction_remains_available_for_submission(self, docker):
        tools = AppWorldTools("project-world", "task", {"supervisor", "spotify"})
        tools.operations.extend(["call"] * (tools.MAX_OPERATIONS - 1))
        with self.subTest("unrelated lookup"):
            result = tools.call({"name": "appworld_api", "arguments": {"operation": "metadata"}})
            self.assertIn("reserved", result["error"])
            docker.assert_not_called()
        submit = {"name": "appworld_api", "arguments": {
            "operation": "call", "app": "supervisor", "api": "complete_task", "parameters": {},
        }}
        self.assertEqual(tools.call(submit), {"done": True})
        self.assertIn("interactions used", tools.call(submit)["error"])
        docker.assert_called_once()

    def test_multiple_tool_failures_must_match_the_settled_next_request(self):
        error = 'RuntimeError: Tenant tool failed: ' + json.dumps({
            'error': {'message': 'RuntimeError', 'type': 'ftrsi_inference_error'},
        })
        message = {'role': 'tool', 'tool_call_id': 'call-1', 'content': json.dumps({'output': error + '\n' + error})}
        native = {'messages': [{'type': 'api_request'}, message, {'type': 'api_request'}]}
        calls = [('first', {'messages': []}), ('next', {'messages': [message]})]
        self.assertEqual(_appworld_tool_failure_counts(native, calls), {1: 2})
        altered = [('first', {'messages': []}), ('next', {'messages': [{**message, 'content': '{}'}]})]
        with self.assertRaisesRegex(ValueError, 'changed before the next model request'):
            _appworld_tool_failure_counts(native, altered)
