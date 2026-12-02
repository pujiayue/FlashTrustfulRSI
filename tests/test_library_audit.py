import unittest
from unittest.mock import patch

from trustrsi.integrations.flashrsi.library_audit import audit_role, reconcile_library_audit


class LibraryAuditReceiptTests(unittest.TestCase):
    def test_partial_filenames_keep_role_and_repeat_distinct(self):
        self.assertEqual(audit_role('heldout-initial-rep2.json','heldout'),('initial',2))
        self.assertEqual(audit_role('heldout-checkpoint-2.json','heldout'),('checkpoint-2',1))
        for filename in ('heldout-initial-rep1.json','heldout-initial-rep0.json','other-initial.json','heldout-executions.json'):
            with self.assertRaises(ValueError):audit_role(filename,'heldout')

    def test_formal_and_nonlibrary_profiles_stop_before_loading_a_model_or_tasks(self):
        manifest=dict(scope='development_only',model='deepseek-flash',formal_data_used=False,runs_formal_eval=False,
                      harness='miniagent',source={'name':'deepswe'})
        for change in ({'formal_data_used':True},{'scope':'formal'},{'harness':'codex'},{'source':{'name':'math'}}):
            with patch('trustrsi.integrations.flashrsi.library_audit.read',return_value={**manifest,**change}), \
                    patch('trustrsi.integrations.flashrsi.library_audit.create_benchmark') as benchmark:
                with self.assertRaisesRegex(ValueError,'original native'):reconcile_library_audit('/unread')
                benchmark.assert_not_called()
