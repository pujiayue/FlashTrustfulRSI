from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from test_sica_fileedit import edits

from flashtrustfulrsi.sica_fileedit_evolution import validate_split
from flashtrustfulrsi.sica_fileedit_debug import invoke
from flashtrustfulrsi.development import ENTRIES


def three():
    rows=edits();last=deepcopy(rows[0]);last.update(filepath='tests/heldout.py',target_commit='6'*40)
    return rows+[last]


class NativeFileEditEvolutionTests(unittest.TestCase):
    def test_disjoint_three_case_design(self):
        validate_split(three())
        self.assertEqual(ENTRIES['sica-fileedit-evolve'],('sica_fileedit_evolution',False))

    def test_heldout_cannot_reuse_training_file_or_commit(self):
        for key in ('filepath','target_commit'):
            rows=three();rows[2][key]=rows[1][key]
            with self.subTest(key=key),self.assertRaises(ValueError):validate_split(rows)
        with self.assertRaises(ValueError):validate_split(edits())

    def test_execution_bundle_contains_only_the_current_case(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'reference/base_agent').mkdir(parents=True);(root/'repository').mkdir()
            rows=three();corpus=root/'dataset.json';corpus.write_text(json.dumps(rows))
            def run(sandbox,command,**kwargs):
                bundle=kwargs['workdir'];visible=json.loads((bundle/'dataset.json').read_text())
                self.assertEqual(visible,[rows[0]])
                self.assertNotIn(rows[2]['target_commit'],(bundle/'dataset.json').read_text())
                self.assertEqual(json.loads((bundle/'request.json').read_text())['case_index'],0)
                return subprocess.CompletedProcess(command,0,json.dumps({'count':len(visible)}),'')
            with patch('flashtrustfulrsi.sica_fileedit_debug.DockerSandbox.run_process',run):
                out=invoke(root/'reference',corpus,root/'repository','offline-fixture',
                           {'mode':'preflight','case_index':0},root/'output',isolate_case=True)
            self.assertEqual(out,{'count':1})
