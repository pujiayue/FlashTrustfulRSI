import tempfile
import unittest
from pathlib import Path
from flashtrustfulrsi.dgm_bash_compat import OLD,NEW,patch_tool

class BashCompatTest(unittest.TestCase):
    def test_exact_patch_and_refuse_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'bash.py';p.write_text('before\n'+OLD+'\nafter')
            patch_tool(p);self.assertEqual(p.read_text(),'before\n'+NEW+'\nafter')
            with self.assertRaises(ValueError):patch_tool(p)
            p.write_text(OLD+'\n'+OLD)
            with self.assertRaises(ValueError):patch_tool(p)

if __name__=='__main__':unittest.main()
