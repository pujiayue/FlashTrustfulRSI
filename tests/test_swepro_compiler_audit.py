import json
import unittest

from trustrsi.integrations.flashrsi.swepro_compiler_audit import TOOL, archived_edits
from trustrsi.integrations.flashrsi.swe_bench_pro import python_rejection_locations


class SweProCompilerAuditTests(unittest.TestCase):
    def test_only_the_last_acknowledged_bytes_bind_an_edit(self):
        path = 'lib/ansible/example.py'
        wire = [
            {'type': 'tool_use', 'id': identifier, 'name': TOOL, 'input': {'operation': 'edit', 'path': path}}
            for identifier in ('first', 'second', 'third')
        ]
        replies = [
            {'written': path, 'sha256': '1' * 64},
            {'written': path, 'sha256': '2' * 64},
            {'error': 'File fragment no longer present'},
        ]
        sdk = [{'content': [{**call, 'type': 'ToolUseBlock'}]} for call in wire]
        sdk.extend({'content': [{'type': 'ToolResultBlock', 'tool_use_id': call['id'],
                                 'content': [{'type': 'text', 'text': json.dumps(receipt)}]}]}
                   for call, receipt in zip(wire, replies, strict=True))
        document = {'messages': sdk, 'output': 'Finished'}
        calls = [
            ('turn', {}, {'content': [call]}) for call in wire
        ] + [('last', {}, {'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': 'Finished'}]})]
        self.assertEqual(archived_edits(document, calls), {path: '2' * 64})
        sdk[-1]['content'][0]['tool_use_id'] = 'another'
        with self.assertRaisesRegex(ValueError, 'observations'):
            archived_edits(document, calls)

    def test_collection_failures_are_bound_to_python_source_locations(self):
        first = 'E   File "/app/lib/ansible/example.py", line 30\nE     thing\nE   IndentationError: expected block\n'
        unrelated = 'E   File "/app/tests/example.py", line 1\nE     thing\nE   SyntaxError: failed\n'
        self.assertEqual(python_rejection_locations(first + unrelated + first),
                         (('lib/ansible/example.py', '30', 'IndentationError'),))
