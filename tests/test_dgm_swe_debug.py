import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from flashtrustfulrsi.dgm_swe_debug import extract_baseline


class SafeArchiveTests(unittest.TestCase):
    def test_rejects_traversal_links_and_git(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);dest=root/'out';dest.mkdir()
            for name,kind in [('../escape',tarfile.REGTYPE),('link',tarfile.SYMTYPE),('.git/config',tarfile.REGTYPE)]:
                path=root/'bad.tar'
                with tarfile.open(path,'w') as tar:
                    info=tarfile.TarInfo(name);info.type=kind
                    if kind==tarfile.SYMTYPE: info.linkname='/etc/passwd'
                    tar.addfile(info,io.BytesIO(b''))
                with self.assertRaises(ValueError): extract_baseline(path,dest)

    def test_extract_regular_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);path=root/'ok.tar';dest=root/'out';dest.mkdir()
            with tarfile.open(path,'w') as tar:
                info=tarfile.TarInfo('package/a.py');info.size=3
                tar.addfile(info,io.BytesIO(b'abc'))
            extract_baseline(path,dest)
            self.assertEqual((dest/'package/a.py').read_bytes(),b'abc')

if __name__=='__main__': unittest.main()
