import json
from pathlib import Path
import tempfile
import unittest
from flashtrustfulrsi.dgm_history_compat import patch_history,report_diagnostics

FIXTURES=Path(__file__).parent/'fixtures/dgm_history'

class DGMHistoryCompatibilityTests(unittest.TestCase):
    def functions(self,patched=True):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'llm_withtools.py';path.write_text((FIXTURES/'converter.py.txt').read_text())
            if patched:patch_history(path)
            namespace={};exec(path.read_text(),namespace)
        exec((FIXTURES/'parser.py.txt').read_text(),namespace)
        return namespace

    def test_responses_output_preserved_and_native_parser_unchanged(self):
        item={'type':'function_call_output','call_id':'fixture','output':'PASSED tests/test_x.py::test_x'}
        original=self.functions(False);self.assertEqual(original['convert_msg_history_openai']([item]),[{'role':'','content':''}])
        adapted=self.functions();msg=adapted['convert_msg_history_openai']([item])[0]
        self.assertEqual(msg['role'],'user');self.assertEqual(msg['content'][0]['text'],'Tool Result: '+item['output'])
        self.assertEqual(adapted['parse_log_pytest'](msg['content'][0]['text']),{}) # single-line prefix, unchanged upstream behavior
        item['output']='test output\nPASSED tests/test_x.py::test_x'
        msg=adapted['convert_msg_history_openai']([item])[0]
        self.assertEqual(adapted['parse_log_pytest'](msg['content'][0]['text']),{'tests/test_x.py::test_x':'PASSED'})

    def test_chat_tool_format_unchanged(self):
        history=[{'role':'tool','content':'output'},{'role':'assistant','content':'hello'}]
        self.assertEqual(self.functions()['convert_msg_history_openai'](history),self.functions(False)['convert_msg_history_openai'](history))

    def test_nontext_responses_rejected(self):
        with self.assertRaisesRegex(ValueError,'must be text'):
            self.functions()['convert_msg_history_openai']([{'type':'function_call_output','output':[]}])

    def test_fixed_source_guard_and_snapshot_unchanged(self):
        source=(FIXTURES/'converter.py.txt').read_text()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'copy.py';path.write_text(source+'\n# outside-function evolution preserved\n')
            patch_history(path);self.assertIn('# outside-function evolution preserved',path.read_text())
            with self.assertRaisesRegex(ValueError,'Unsupported'):patch_history(path)
            path.write_text(source.replace("role = msg.get('role', '')","role = 'changed'"));before=path.read_bytes()
            with self.assertRaisesRegex(ValueError,'Unsupported'):patch_history(path)
            self.assertEqual(path.read_bytes(),before)
        self.assertEqual((FIXTURES/'converter.py.txt').read_text(),source)

    def test_frozen_summaries_do_not_become_test_identities(self):
        ns=self.functions()
        for case in json.loads((FIXTURES/'frozen_summaries.json').read_text()):
            msg=ns['convert_msg_history_openai']([{'type':'function_call_output','output':case['output']}])[0]
            self.assertEqual(ns['parse_log_pytest'](msg['content'][0]['text']),{})

    def test_empty_malformed_missing_report_is_unavailable_not_zero(self):
        for log in ['', '<test_report>{}</test_report>', '<test_report>not a report</test_report>']:
            d=report_diagnostics(log);self.assertEqual(d['status'],'unavailable');self.assertFalse(d['formal_ready'])
            for row in d['reports']:self.assertIsNone(row['measured_score']);self.assertIsNone(row['reported_test_count'])

    def test_nonempty_report_remains_unverified_not_measured(self):
        d=report_diagnostics("<test_report>{'tests/x':'PASSED'}</test_report>")
        self.assertEqual(d['status'],'unverified_native_report');self.assertFalse(d['formal_ready'])
        self.assertIsNone(d['reports'][0]['measured_score']);self.assertEqual(d['reports'][0]['reported_test_count'],1)
