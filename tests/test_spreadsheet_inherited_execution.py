"""Inherited audit rows retain their original execution identity and hash."""
from pathlib import Path
import tempfile
import unittest
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.spreadsheetbench2_receipts import _inherited_execution


class SpreadsheetInheritedExecutionTests(unittest.TestCase):
    def test_inheritance_does_not_relabel_a_fresh_execution_as_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'parent.json';source.write_text('sealed')
            child=Path(directory)/'heldout-initial.json';child.write_text('sealed')
            row={'role':'initial','repetition':1,'snapshot_id':'parent','evidence':child.name,
                 'sha256':digest(child),'reused':False,'witnesses':['original']}
            manifests={'heldout':{'executions':[row]}}
            result=_inherited_execution(manifests,'heldout',child,source)
            self.assertIs(result['reused'],False)
            self.assertIs(result['inherited'],True)
            self.assertNotIn('witnesses',result)
            child.write_text('changed')
            with self.assertRaises(ValueError):
                _inherited_execution(manifests,'heldout',child,source)
