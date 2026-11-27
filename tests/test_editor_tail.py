from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from trustrsi.evidence.editor_tail import EditorTail, reference_aliases, relocate


class EditorTailTests(unittest.TestCase):
    def test_only_native_reference_names_are_relocated(self):
        core = "same evidence\nModule reference directories (do not edit): "
        a = '{"logic":"modules-a/logic/checkout-x"}'
        b = '{"logic":"modules-b/logic/checkout-y"}'
        aliases = reference_aliases(core + a, core + b)
        self.assertEqual(
            relocate("modules-a/logic/checkout-x/file", aliases),
            "modules-b/logic/checkout-y/file",
        )
        self.assertFalse(reference_aliases(core + a, "other" + core + b))
        with self.assertRaisesRegex(ValueError, "Unexpected native"):
            reference_aliases(core + a, core + '{"logic":"../../escape"}')

    def test_real_transcript_is_restored_once_per_request_with_tools_bound(self):
        tail = EditorTail.__new__(EditorTail)
        base = [{"role": "user", "content": "question"}]
        old = base + [{"role": "assistant", "content": "first result"}]
        tool = {"type": "function", "function": {"name": "write_file"}}
        tail.first = {"messages": base}
        tail.request = {"messages": old, "tools": [tool]}
        tail.receipt = {"prior_successful_calls": 1}
        tail.aliases = {}
        with tempfile.TemporaryDirectory() as temp:
            provider = Mock(return_value={})
            send = tail.bind(provider, Path(temp))
            send("chat", {"messages": base, "tools": [tool]}, request_id="new-1")
            delivered = provider.call_args.args[1]["messages"]
            self.assertEqual(delivered[:2], old)
            self.assertEqual(len(delivered), 3)
            with self.assertRaisesRegex(ValueError, "tools changed"):
                send("chat", {"messages": base, "tools": [{"name": "other"}]})
            with self.assertRaisesRegex(ValueError, "prompt differs"):
                send("chat", {"messages": [{"role": "user", "content": "wrong"}]})
            self.assertEqual(provider.call_count, 1)
