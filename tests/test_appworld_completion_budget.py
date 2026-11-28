import unittest
from unittest.mock import patch

from trustrsi.integrations.flashrsi.appworld import AppWorldTools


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
