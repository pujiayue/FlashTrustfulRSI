"""Reuse sealed runs without counting a resumed alias as a new experiment."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trustrsi.experiments.reports.coverage import merge_attempts


class CoverageMergeTests(unittest.TestCase):
    def test_new_runs_append_without_changing_existing_results(self):
        previous=[{'batch':'/fixture/old','job_id':'same','scores':{'value':0}}]
        new=[{'batch':'/fixture/new','job_id':'same','scores':{'value':1}}]
        merged=merge_attempts(previous,new)
        self.assertEqual(merged,previous+new)
        self.assertEqual(len(previous),1)
        self.assertIs(merged[0],previous[0])

    def test_identical_and_symlinked_physical_runs_are_rejected(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);(root/'real').mkdir();(root/'alias').symlink_to(root/'real',target_is_directory=True)
            old={'batch':str(root/'real'),'job_id':'run'}
            alias={'batch':str(root/'alias'),'job_id':'run'}
            for added in (old,alias):
                with self.subTest(added=added),self.assertRaisesRegex(ValueError,'Duplicate physical run'):
                    merge_attempts([old],[added])
