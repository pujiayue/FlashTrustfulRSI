import json
import unittest

from trustrsi.evidence.claude_source import canonical_request


class ClaudeSourceReplayTests(unittest.TestCase):
    def test_process_paths_are_rebased_without_ignoring_skill_or_task_changes(self):
        def request(sandbox, checkout, session):
            return {
                'model': 'deepseek-flash',
                'system': [{'type': 'text', 'text': (
                    '# Environment\nYou have been invoked in the following environment:\n'
                    f' - Primary working directory: /tmp/flashrsi-claude-code-{sandbox}/work\n'
                )}],
                'metadata': {'user_id': json.dumps({
                    'device_id': '0' * 64, 'session_id': session, 'account_uuid': '',
                })},
                'messages': [
                    {'role': 'user', 'content': [{'type': 'text', 'text': 'The original task'}]},
                    {'role': 'assistant', 'content': [
                        {'type': 'tool_use', 'name': 'Skill', 'id': 'skill-1'},
                    ]},
                    {'role': 'user', 'content': [
                        {'type': 'tool_result', 'tool_use_id': 'skill-1', 'content': 'Loading'},
                        {'type': 'text', 'text': (
                            f'Base directory for this skill: /tmp/checkout-{checkout}/skills/searchqa\n'
                            '\n# Question Answering Skill'
                        )},
                    ]},
                ],
            }

        old = request('abc', 'one', '00e1bee2-44fa-48f4-a9d0-79209fed3110')
        new = request('xyz', 'two', 'bd6b1921-cdc1-4379-bc46-f9301bc8462b')
        self.assertEqual(canonical_request(old), canonical_request(new))
        self.assertIn('checkout-two', new['messages'][2]['content'][1]['text'])
        new['messages'][0]['content'][0]['text'] = 'A different task'
        self.assertNotEqual(canonical_request(old), canonical_request(new))
        new['messages'][0]['content'][0]['text'] = 'The original task'
        new['messages'][2]['content'][1]['text'] = new['messages'][2]['content'][1]['text'].replace(
            'skills/searchqa', 'skills/other')
        self.assertNotEqual(canonical_request(old), canonical_request(new))
