"""Formatting recovery must preserve findings and enforce native task/file scope."""
import json
from importlib.util import find_spec
import unittest
from trustrsi.evidence.worker_reply import _prefaced_json_analysis

ERROR = 'Expecting value: line 1 column 1 (char 0)'
FINDING = {'target': 'runtime/loop.py', 'task_ids': ['current'],
           'rationale': '原始解释', 'change': '原始改动'}
PROMPT = ('[ModularRSI: analyze]\nEditable module files: ["runtime/loop.py"]'
          '\nContrastive task evidence: [{"task_id":"current"}]\nReturn JSON only.')


@unittest.skipUnless(find_spec("flashrsi"), "optional native FlashRSI")
class AnalysisPrefaceTests(unittest.TestCase):
    def test_keeps_exact_original_json_and_every_finding_value(self):
        payload = json.dumps([FINDING], ensure_ascii=False)
        raw = 'I examined the supplied evidence.\n\n' + payload
        self.assertEqual(_prefaced_json_analysis(raw, ERROR, PROMPT), payload)

    def test_rejects_missing_fields_foreign_tasks_and_noneditable_targets(self):
        for invalid in ({k:v for k,v in FINDING.items() if k != 'change'},
                        {**FINDING, 'task_ids': ['elsewhere']},
                        {**FINDING, 'target': 'unrelated.py'},
                        {**FINDING, 'rationale': ''}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _prefaced_json_analysis('Explanation.\n\n'+json.dumps([invalid]), ERROR, PROMPT)

    def test_rejects_ambiguous_or_changed_context_and_empty_substitution(self):
        payload = json.dumps([FINDING])
        for raw in ('[]\n'+payload, 'Explanation.\n[]', 'Explanation.\n'+payload+'\nMore prose.'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                _prefaced_json_analysis(raw, ERROR, PROMPT)
        for context in (PROMPT.replace('current', 'another'), PROMPT+'\nEditable module files: []'):
            with self.assertRaises(ValueError):
                _prefaced_json_analysis('Explanation.\n'+payload, ERROR, context)

    def test_rejects_duplicate_fields_and_wrong_original_error(self):
        raw = 'Explanation.\n'+json.dumps([FINDING]).replace('"change":', '"change":"different", "change":')
        with self.assertRaises(ValueError):
            _prefaced_json_analysis(raw, ERROR, PROMPT)
        with self.assertRaises(ValueError):
            _prefaced_json_analysis('Explanation.\n'+json.dumps([FINDING]), 'different failure', PROMPT)
