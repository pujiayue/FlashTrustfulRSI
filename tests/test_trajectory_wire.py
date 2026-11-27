import base64
import unittest
import zlib
from unittest.mock import patch

from trustrsi.integrations.flashrsi.runtime import trajectory_wire as wire


class TrajectoryWireTests(unittest.TestCase):
    def test_large_unicode_trace_roundtrips_with_all_messages_and_old_json_still_reads(self):
        record = {'output': '完成', 'messages': ['中间观测' * 26000] * 20, 'usage': {}}
        payload = wire.encode_trajectory(record)
        self.assertTrue(payload.startswith(wire.PREFIX))
        self.assertLess(len(payload), 4 << 20)
        self.assertEqual(wire.decode_trajectory(payload + '\n'), record)
        self.assertEqual(wire.decode_trajectory(wire.encode_trajectory({'old': True})), {'old': True})

    def test_truncated_concatenated_and_expanded_payloads_are_rejected(self):
        data = zlib.compress(b'{"test": 1}')
        for bad in (data[:-1], data + data):
            with self.assertRaises(ValueError):
                wire.decode_trajectory(wire.PREFIX + base64.b64encode(bad).decode())
        with patch.object(wire, 'DECODED_LIMIT', 5), self.assertRaises(ValueError):
            wire.decode_trajectory(wire.PREFIX + base64.b64encode(data).decode())
