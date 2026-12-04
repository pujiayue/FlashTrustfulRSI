"""Verify that parallel historical reads spend the original tool allowance."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.integrations.flashrsi.final_control import _FinalPiControl, _ordered_reads, _terminal_tool_arguments


class FinalControlReplayTests(unittest.TestCase):
    def test_replay_preserves_original_read_at_the_edit_reserve_boundary(self):
        first = {"name": "library_files", "arguments": {"operation": "read", "path": "source.js"}}
        second = {"name": "library_files", "arguments": {"operation": "read", "path": "other.js"}}
        available = {"content": "original", "remaining_operations": 4}
        refused = {"error": "Only edit and write are available", "remaining_operations": 4}
        handler = Mock(side_effect=[available, refused])
        reads = [(signature(second), second, refused), (signature(first), first, available)]
        replay = _ordered_reads(handler, {1: reads}, lambda: 1, 2, strict=True)
        with self.assertRaisesRegex(ValueError, "Unexpected task read"):
            replay({**first, "arguments": {"operation": "write"}})
        handler.assert_not_called()
        self.assertEqual(replay(second), refused)
        self.assertEqual(replay(first), available)
        self.assertEqual([call.args[0] for call in handler.call_args_list], [first, second])
        with self.assertRaisesRegex(ValueError, "repeat"):
            replay(second)

    def test_terminal_replay_ignores_json_whitespace_without_changing_tool_values(self):
        def request(arguments):
            return {"messages": [{"role": "assistant", "tool_calls": [
                {"id": "original", "function": {"name": "read", "arguments": arguments}},
            ]}, {"role": "tool", "tool_call_id": "original", "content": "original observation"}]}

        first = request('{"path": "source.js", "offset": 0}')
        same = request('{"offset":0,"path":"source.js"}')
        changed = request('{"offset":1,"path":"source.js"}')
        self.assertEqual(_terminal_tool_arguments(first), _terminal_tool_arguments(same))
        self.assertNotEqual(_terminal_tool_arguments(first), _terminal_tool_arguments(changed))

    def test_pi_replay_reports_hashes_and_blocks_new_calls_on_a_mismatch(self):
        control = _FinalPiControl.__new__(_FinalPiControl)
        config = {"source_dir": "/sealed", "max_turns": 1}
        control.inputs = {"config": config}
        control.cap = 1
        control.replayed = []
        original = {"model": "deepseek-flash", "messages": [{"role": "user", "content": "sealed task"}]}
        altered = {**original, "messages": [{"role": "user", "content": "altered task"}]}
        request = control.invocation + "-0001"
        control.calls = [(request, original, {}, 0, 0, signature(original))]
        control.compare = lambda body: body
        provider = Mock()
        with TemporaryDirectory() as temp:
            directory = Path(temp) / control.invocation
            directory.mkdir()
            replay = control.bind(directory, {"config": {**config, "max_turns": 9}}, provider)
            with self.assertRaisesRegex(ValueError, "diverged"):
                replay("chat", altered, request_id=request)
            raw = (directory / "frozen-pi-replay-mismatch.json").read_text()
            witness = json.loads(raw)
            self.assertEqual(witness["failure"], "normalized_request_mismatch")
            self.assertNotEqual(witness["expected_normalized_sha256"], witness["observed_normalized_sha256"])
            self.assertNotIn("altered task", raw)
            self.assertNotIn("sealed task", raw)
            self.assertEqual(witness["matched_archive_requests"], 0)
            provider.assert_not_called()
