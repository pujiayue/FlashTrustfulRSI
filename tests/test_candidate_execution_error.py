"""Candidate code failure must reach screening without hiding failed audits."""
import unittest

from trustrsi.integrations.flashrsi.runtime.validation import isolated_candidate_error


class CandidateExecutionErrorTests(unittest.TestCase):
    def test_only_pre_inference_child_source_errors_are_screenable(self):
        document = {'status': 'error', 'output': '',
                    'error_message': "name '_OBSERVATION_LIMIT' is not defined"}
        boundary = dict(role='source', snapshot='child', initial_snapshot='parent',
                        calls=0, wire_errors=[])
        self.assertTrue(isolated_candidate_error(document, **boundary))
        for change in ({'role': 'heldout-selected'}, {'snapshot': 'parent'},
                       {'calls': 1}, {'wire_errors': ['BudgetExceeded']}):
            with self.subTest(change=change):
                self.assertFalse(isolated_candidate_error(document, **(boundary | change)))
        for change in ({'status': 'finished'}, {'output': 'partial answer'},
                       {'error_message': ''}, {'messages': [
                           {'type': 'error', 'message': "No module named 'tree_sitter'"}]}):
            with self.subTest(change=change):
                self.assertFalse(isolated_candidate_error(document | change, **boundary))
