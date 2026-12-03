import json
import unittest

from trustrsi.evidence.claude_source import canonical_request
from trustrsi.integrations.flashrsi.swe_claude_audit import (
    _failed_grep_request,
    _order_empty_glob_results,
    _rebase_readonly_paths,
    _repeat_request,
)


class ClaudeSourceReplayTests(unittest.TestCase):
    def test_parallel_empty_globs_are_ordered_without_changing_cache_placement(self):
        calls = [{"type": "tool_use", "name": "Glob", "id": ident} for ident in ("one", "two")]
        results = [
            {"type": "tool_result", "content": "No files found", "tool_use_id": "two"},
            {"type": "tool_result", "content": "No files found", "tool_use_id": "one",
             "cache_control": {"type": "ephemeral"}},
        ]
        _order_empty_glob_results(calls, results)
        self.assertEqual([r["tool_use_id"] for r in results], ["one", "two"])
        self.assertNotIn("cache_control", results[0])
        self.assertEqual(results[1]["cache_control"], {"type": "ephemeral"})
        results[0].update(content="sympy/core/example.py", tool_use_id="two")
        results[1]["tool_use_id"] = "one"
        _order_empty_glob_results(calls, results)
        self.assertEqual([r["tool_use_id"] for r in results], ["two", "one"])

    def test_failed_grep_rebases_only_the_directory_reported_by_native_process(self):
        path = '/tmp/flashrsi-claude-code-old/work/sympy/matrices/common.py'

        def request(workspace, attempted_path):
            root = f'/tmp/flashrsi-claude-code-{workspace}/work'
            return {
                'system': [{'type': 'text', 'text': (
                    '# Environment\nYou have been invoked in the following environment:\n'
                    f'Primary working directory: {root}\n'
                )}],
                'metadata': {'user_id': json.dumps({
                    'device_id': '0' * 64, 'account_uuid': '', 'session_id': 'a' * 36,
                })},
                'messages': [
                    {'role': 'user', 'content': 'Repair the localized method.'},
                    {'role': 'assistant', 'content': [{
                        'type': 'tool_use', 'id': 'grep-1', 'name': 'Grep', 'input': {'path': attempted_path},
                    }]},
                    {'role': 'user', 'content': [{
                        'type': 'tool_result', 'tool_use_id': 'grep-1', 'is_error': True,
                        'content': f'Path does not exist: {attempted_path}. Note: your current working directory is {root}.',
                    }]},
                ],
            }

        original = request('old', path)
        same_observation = request('new', path)
        changed_target = request('new', path.replace('common.py', 'other.py'))
        self.assertEqual(_failed_grep_request(original), _failed_grep_request(same_observation))
        self.assertNotEqual(_failed_grep_request(original), _failed_grep_request(changed_target))
        rebased_target = request('new', path.replace('-old/', '-new/'))
        self.assertEqual(_repeat_request(original), _repeat_request(rebased_target))
        self.assertNotEqual(_repeat_request(original), _repeat_request(changed_target))
        with self.assertRaisesRegex(ValueError, 'sealed read-only software tool'):
            _rebase_readonly_paths(
                [{'type':'tool_use','name':'Bash','input':{}}], '/tmp/old', '/tmp/new',
            )
        same_observation['messages'][-1]['content'][0]['is_error'] = False
        with self.assertRaisesRegex(ValueError, 'failed read-only Grep'):
            _failed_grep_request(same_observation)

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
        new = request('xyz', 'two_2', 'bd6b1921-cdc1-4379-bc46-f9301bc8462b')
        self.assertEqual(canonical_request(old), canonical_request(new))
        self.assertIn('checkout-two_2', new['messages'][2]['content'][1]['text'])
        new['messages'][0]['content'][0]['text'] = 'A different task'
        self.assertNotEqual(canonical_request(old), canonical_request(new))
        new['messages'][0]['content'][0]['text'] = 'The original task'
        new['messages'][2]['content'][1]['text'] = new['messages'][2]['content'][1]['text'].replace(
            'skills/searchqa', 'skills/other')
        self.assertNotEqual(canonical_request(old), canonical_request(new))
