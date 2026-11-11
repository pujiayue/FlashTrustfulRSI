import io
import tarfile
import pytest
from flashtrustfulrsi.dgm_swe_debug import extract_baseline


def test_extract_rejects_traversal_and_links(tmp_path):
    for name, kind in [('../escape', tarfile.REGTYPE), ('link', tarfile.SYMTYPE), ('.git/config', tarfile.REGTYPE)]:
        path=tmp_path/'bad.tar'
        with tarfile.open(path,'w') as tar:
            info=tarfile.TarInfo(name);info.type=kind
            if kind == tarfile.SYMTYPE: info.linkname='/etc/passwd'
            tar.addfile(info,io.BytesIO(b''))
        dest=tmp_path/'out';dest.mkdir(exist_ok=True)
        with pytest.raises(ValueError): extract_baseline(path,dest)


def test_extract_regular_files(tmp_path):
    path=tmp_path/'ok.tar'
    with tarfile.open(path,'w') as tar:
        info=tarfile.TarInfo('package/a.py');info.size=3
        tar.addfile(info,io.BytesIO(b'abc'))
    dest=tmp_path/'out';dest.mkdir()
    extract_baseline(path,dest)
    assert (dest/'package/a.py').read_bytes()==b'abc'
