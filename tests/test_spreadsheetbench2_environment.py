import importlib.util
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from trustrsi.integrations.flashrsi.spreadsheetbench2 import WorkbookTools
from trustrsi.integrations.flashrsi.spreadsheetbench2_receipts import (
    SpreadsheetAuditTail, SpreadsheetPiCompletionTail, _hermes_inspected_request, _workbook_request_values,
)


class SpreadsheetContinuationTests(unittest.TestCase):
    def test_miniagent_audit_ignores_formula_address_but_preserves_cells(self):
        from trustrsi.integrations.flashrsi.spreadsheet_mini_audit import _MiniWorkbookBudgetTail

        def request(address, value):
            return {"messages": [{"role": "tool", "tool_call_id": "read-1", "content": json.dumps({
                "rows": [[f"<openpyxl.worksheet.formula.ArrayFormula object at {address}>", value]],
            })}]}

        original = request("0x123", 5)
        matches = _MiniWorkbookBudgetTail.matches_request
        self.assertTrue(matches(original, request("0x456", 5)))
        self.assertFalse(matches(original, request("0x456", 6)))

    def test_claude_workbook_read_alias_preserves_arguments_and_declared_tool(self):
        from trustrsi.integrations.flashrsi.spreadsheet_claude_audit import _restore_read_name

        name = "mcp__trustrsi_task__workbook_read"
        values = {"sheet": "Data", "first_col": 1, "last_col": 2, "first_row": 2, "last_row": 4}
        request = {"tools": [{"name": name, "input_schema": {"properties": dict.fromkeys(values)}}]}
        bad = "mcp__trustrsi_task__workbook_workbook_read"
        call = {"type": "tool_use", "id": "read-1", "name": bad, "input": values}
        reply = {"content": [call]}
        self.assertEqual(_restore_read_name(request, reply), {"content": [{**call, "name": name}]})
        self.assertEqual(reply["content"][0]["name"], bad)
        with self.assertRaisesRegex(ValueError, "declared workbook read"):
            _restore_read_name(request, {"content": [{**call, "input": {**values, "first_row": 0}}]})

    def test_hermes_replay_preserves_task_and_localizes_runtime_metadata(self):
        def request(root, other, date="Sunday, November 29, 2026", run="abcdefgh"):
            return {"messages": [
                {"role": "system", "content": (
                    f"Use {root}/profiles/<name>/. Keep {other}.\n"
                    f"Conversation started: {date} (UTC, UTC+00:00)\n"
                    f"Working directory: /tmp/flashrsi-hermes-{run}/work\n"
                    f"Scratch directory: /tmp/flashrsi-hermes-shell-{run}/scratch"
                )},
                {"role": "user", "content": "The same workbook task."},
            ]}
        one, two = "/tmp/checkout-abcd1234", "/tmp/checkout-efgh5678"
        original = _workbook_request_values(request(one, "the rule"), "hermes")
        next_day = request(two, "the rule", "Monday, November 30, 2026", "ijklmnop")
        self.assertEqual(original, _workbook_request_values(next_day, "hermes"))
        self.assertNotEqual(original, _workbook_request_values(request(two, "another rule"), "hermes"))

    def test_hermes_workspace_listing_preserves_the_inspected_tool_source(self):
        command = "ls -la /workspace /workspace/environment; cat /workspace/environment/tool.py | head -80"

        def request(clock, source):
            listing = (
                f"/workspace:\ntotal 2\ndrwxr-xr-x 5 root root 4096 Nov 30 {clock} .\n"
                f"\n/workspace/environment:\ntotal 16\ndrwxr-xr-x 2 root root 4096 Nov 30 {clock} .\n"
                f"drwxr-xr-x 5 root root 4096 Nov 30 {clock} ..\n"
                f"-rw-r--r-- 1 root root 1617 Nov 30 {clock} catalog.json\n"
                f"-rw-r--r-- 1 root root 1169 Nov 30 {clock} tool.py\n{source}"
            )
            return {"messages": [
                {"role": "assistant", "tool_calls": [{"id": "inspect", "function": {
                    "name": "terminal", "arguments": json.dumps({"command": command}),
                }}]},
                {"role": "tool", "tool_call_id": "inspect", "content": json.dumps({"output": listing})},
            ]}

        old = _workbook_request_values(request("01:27", "import sys\n"), "hermes")
        self.assertEqual(old, _workbook_request_values(request("01:33", "import sys\n"), "hermes"))
        self.assertNotEqual(old, _workbook_request_values(request("01:33", "import json\n"), "hermes"))

    def test_hermes_request_inspection_matches_only_the_bound_seed_path(self):
        def inspected(path, prompt):
            payload = json.dumps({"prompt": prompt, "config": {"source_dir": path}}, indent=2)
            return json.dumps({"output": "import sys\n" + payload})

        old = _hermes_inspected_request(inspected("/original/seed", "same task"), "/original/seed")
        self.assertEqual(old, _hermes_inspected_request(inspected("/replay/seed", "same task"), "/replay/seed"))
        self.assertNotEqual(old, _hermes_inspected_request(inspected("/replay/seed", "new task"), "/replay/seed"))
        self.assertNotEqual(old, _hermes_inspected_request(inspected("/other/seed", "same task"), "/replay/seed"))

    def test_resume_only_after_matching_each_settled_request(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            original = directory / 'input.json'
            payload = {'snapshot_id': 'selected', 'config': {'source_dir': '/recorded/seed'}}
            original.write_text(json.dumps(payload))
            call_id = 'heldout-frozen-000001-0001'
            body = {'messages': [{'role': 'user', 'content': 'Read the workbook'}]}
            request = {'stream': False, 'thinking': {'type': 'disabled'}, **body}
            rows = [(call_id, request, {'id': 'original'}, 6, 1, 'sealed-sha')]
            tail = SpreadsheetAuditTail('pi', (original,), 'heldout-frozen', rows)
            sent = []

            def send(protocol, request, request_id=None):
                sent.append(request_id)
                return {'id': 'new'}

            relay = tail.bind(directory, {**payload, 'config': {'source_dir': '/continued/seed'}}, send)
            with self.assertRaisesRegex(ValueError, 'differs'):
                relay('chat', {'messages': []}, call_id)
            self.assertFalse(tail.used)
            self.assertEqual(sent, [])
            self.assertEqual(relay('chat', body, call_id), {'id': 'original'})
            self.assertTrue(tail.used)
            with self.assertRaisesRegex(ValueError, 'repeat a settled'):
                relay('chat', body, call_id)
            self.assertEqual(relay('chat', body, 'heldout-frozen-000001-0002'), {'id': 'new'})
            self.assertEqual(sent, ['heldout-frozen-000001-0002'])

    def test_pi_turn_limit_allows_one_final_answer_without_tools(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            original = directory / "input.json"
            config = {"source_dir": "/recorded/seed", "max_turns": 1}
            payload = {"snapshot_id": "selected", "config": config}
            original.write_text(json.dumps(payload))
            first = f"{directory.name}-0001"
            final = f"{directory.name}-0002"
            body = {"messages": [{"role": "user", "content": "Edit this workbook."}]}
            request = {"stream": False, "thinking": {"type": "disabled"}, **body}
            tail = SpreadsheetPiCompletionTail((original,), "heldout-selected",
                                               [(first, request, {"id": "archived"}, 6, 1, "sha")])
            bound = tail.prepare_target_config(config)
            self.assertEqual(bound["max_turns"], 2)
            self.assertEqual(config["max_turns"], 1)
            sent = []

            def invoke(protocol, modified, request_id=None):
                sent.append((protocol, modified, request_id))
                return {"id": "final"}

            relay = tail.bind(directory, {**payload, "config": bound}, invoke)
            self.assertEqual(relay("chat", body, first), {"id": "archived"})
            self.assertFalse(tail.used)
            with self.assertRaisesRegex(ValueError, "Unexpected generation"):
                relay("chat", body, f"{directory.name}-0003")
            self.assertEqual(sent, [])
            self.assertEqual(relay("chat", body, final), {"id": "final"})
            self.assertTrue(tail.used)
            self.assertEqual(sent[0][2], final)
            self.assertEqual(sent[0][1]["tool_choice"], "none")
            with self.assertRaisesRegex(ValueError, "Unexpected generation"):
                relay("chat", body, final)

    def test_formula_addresses_change_without_changing_the_tool_reply(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            original = directory / 'input.json'
            payload = {'snapshot_id': 'selected', 'config': {'source_dir': '/recorded/seed'}}
            original.write_text(json.dumps(payload))
            call_id = 'heldout-frozen-000001-0001'
            body = {'messages': [{'role': 'tool', 'content':
                                 'A1: <openpyxl.worksheet.formula.ArrayFormula object at 0xabc>'}]}
            request = {'stream': False, 'thinking': {'type': 'disabled'}, **body}
            tail = SpreadsheetAuditTail('pi', (original,), 'heldout-frozen',
                                        [(call_id, request, {'id': 'sealed'}, 6, 1, 'sha')])
            relay = tail.bind(directory, payload, lambda *_args, **_kwargs: self.fail('Unnecessary request'))
            changed_type = {'messages': [{'role': 'tool', 'content':
                                         'A1: <openpyxl.worksheet.formula.DataTableFormula object at 0xdef>'}]}
            with self.assertRaisesRegex(ValueError, 'differs'):
                relay('chat', changed_type, call_id)
            changed_address = {'messages': [{**body['messages'][0],
                                            'content': body['messages'][0]['content'].replace('0xabc', '0xdef')}]}
            self.assertEqual(relay('chat', changed_address, call_id), {'id': 'sealed'})

    def test_pi_replay_uses_the_current_sandbox_working_directory(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            original = directory / 'input.json'
            payload = {'snapshot_id': 'selected', 'config': {'source_dir': '/recorded/seed'}}
            original.write_text(json.dumps(payload))
            call_id = 'heldout-frozen-000001-0001'
            previous = '/tmp/flashrsi-pi-previous/work'
            current = '/tmp/flashrsi-pi-current0/work'
            def body(path):
                return {'messages': [{'role': 'system', 'content': f'<cwd>\n{path}\n</cwd>'}]}

            args = json.dumps({'command': f'cd {previous} && pwd'})
            reply = {'choices': [{'message': {'tool_calls': [{'function': {'arguments': args}}]}}]}
            request = {'stream': False, 'thinking': {'type': 'disabled'}, **body(previous)}
            tail = SpreadsheetAuditTail('pi', (original,), 'heldout-frozen',
                                        [(call_id, request, reply, 6, 1, 'sha')])
            relay = tail.bind(directory, payload, lambda *_args, **_kwargs: self.fail('Unnecessary request'))
            result = relay('chat', body(current), call_id)
            observed = result['choices'][0]['message']['tool_calls'][0]['function']['arguments']
            self.assertEqual(json.loads(observed), {'command': f'cd {current} && pwd'})
            self.assertEqual(reply['choices'][0]['message']['tool_calls'][0]['function']['arguments'], args)


@unittest.skipUnless(importlib.util.find_spec('openpyxl'), 'requires openpyxl')
class WorkbookSubmissionTests(unittest.TestCase):
    def test_scan_uses_full_reader_dimensions_when_cached_sheet_omits_them(self):
        from openpyxl import Workbook

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            workbook = Workbook()
            workbook.active['C2'] = '#REF!'
            workbook.save(base / 'with-metadata.xlsx')
            source = base / 'without-dimension.xlsx'
            with ZipFile(base / 'with-metadata.xlsx') as original, ZipFile(source, 'w') as patched:
                for name in original.namelist():
                    data = original.read(name)
                    if name == 'xl/worksheets/sheet1.xml':
                        data, removed = re.subn(rb'<dimension[^>]*/>', b'', data)
                        self.assertEqual(removed, 1)
                    patched.writestr(name, data)
            tools = WorkbookTools(source, base / 'submission.xlsx', {})
            scan = tools.call({'name': 'workbook_scan_errors', 'arguments': {}})
            self.assertEqual(scan['total_original_errors'], 1)
            self.assertEqual(scan['original_errors'][0]['cell'], 'C2')

    def test_bounded_tools_submit_an_edited_workbook_once(self):
        from openpyxl import Workbook, load_workbook

        with TemporaryDirectory() as tmp:
            source, output = (Path(tmp) / file for file in ('original.xlsx', 'submitted.xlsx'))
            workbook = Workbook()
            workbook.active['A1'] = '#REF!'
            workbook.active['B1'] = 3
            workbook.save(source)
            tools = WorkbookTools(source, output, {})
            def call(name, **args):
                return tools.call({'name': name, 'arguments': args})
            scan = call('workbook_scan_errors')
            self.assertEqual(scan['total_original_errors'], 1)
            self.assertEqual(scan['original_errors'][0]['cell'], 'A1')
            for _ in range(WorkbookTools.MAX_OPERATIONS - len(tools.records) - 1):
                last_read = call('workbook_sheets')
            self.assertEqual(last_read['remaining_read_or_edit_operations'], 1)
            edit = call('workbook_edit', sheet='Sheet', edits=[{'cell': 'A1', 'value': '=B1'}])
            self.assertEqual(edit['written'], ['A1'])
            self.assertTrue(call('workbook_submit')['submitted'])
            self.assertIn('error', call('workbook_submit'))
            self.assertEqual(load_workbook(source).active['A1'].value, '#REF!')
            result = load_workbook(output)
            self.assertEqual(result.active['A1'].value, '=B1')
            self.assertEqual(result.active['B1'].value, 3)
