import base64
from copy import deepcopy
import unittest

from flashtrustfulrsi.sica_fileedit_debug import validate_rows


def edits():
    return [{'repo_name':'psf/requests','filepath':f'src/requests/f{i}.py',
             'base_commit':str(i+1)*40,'target_commit':str(i+3)*40,
             'git_base_sha256':'a'*64,'git_target_sha256':'b'*64,
             'base_content':base64.b64encode(b'old\n').decode(),
             'target_content':base64.b64encode(b'new\n').decode()} for i in range(2)]


class FileEditContractTests(unittest.TestCase):
    def test_bounded_public_pair(self):
        validate_rows(edits())

    def test_unsafe_paths_and_other_repositories(self):
        for field,value in [('filepath','../../escape.py'),('filepath','/tmp/escape.py'),
                            ('repo_name','unreviewed/other'),('base_commit','main')]:
            with self.subTest(field=field,value=value), self.assertRaises(ValueError):
                rows=edits();rows[0][field]=value;validate_rows(rows)

    def test_duplicate_target_rejected(self):
        rows=edits();rows[1]['target_commit']=rows[0]['target_commit']
        with self.assertRaises(ValueError):validate_rows(rows)

    def test_noop_and_oversized_target_rejected(self):
        for content in [b'old\n',b'x'*65537,b'x\n'*1000]:
            rows=deepcopy(edits());rows[0]['target_content']=base64.b64encode(content).decode()
            with self.subTest(content_length=len(content)),self.assertRaises(ValueError):validate_rows(rows)

    def test_not_a_two_case_pair(self):
        for rows in [[],edits()[:1],edits()+edits()]:
            with self.assertRaises(ValueError):validate_rows(rows)
