import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trustrsi.integrations.flashrsi.spreadsheetbench2 import WorkbookTools


@unittest.skipUnless(importlib.util.find_spec('openpyxl'), 'requires openpyxl')
class WorkbookSubmissionTests(unittest.TestCase):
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
