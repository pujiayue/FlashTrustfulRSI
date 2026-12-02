"""Node may report its own syntax failure without Mocha's exception prefix."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from trustrsi.integrations.flashrsi.swe_bench_pro import verify_javascript_rejection


class JavaScriptSyntaxWitnessTests(unittest.TestCase):
    def check(self,prefix='',*,changed=True,syntax=True):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'run-script-stderr.txt').write_text(prefix+'/app/src/database/redis/sorted.js:256\n'
                '  const value = await db.call();\nSyntaxError: await is only valid in async functions\n')
            diff=NS(stdout=b'src/database/redis/sorted.js\0' if changed else b'other.js\0')
            node=NS(returncode=1 if syntax else 0,stdout=b'',
                    stderr=b'/app/src/database/redis/sorted.js:256\nSyntaxError: invalid await\n')
            with patch('trustrsi.integrations.flashrsi.swe_bench_pro.docker',side_effect=[diff,node]):
                return verify_javascript_rejection('isolated',root)

    def test_direct_node_error_and_original_mocha_wrapper_need_same_independent_check(self):
        for prefix in ('',' Exception during run: '):
            with self.subTest(prefix=prefix):
                result=self.check(prefix)
                self.assertEqual(result['validator'],'node --check')
                self.assertEqual(result['file'],'src/database/redis/sorted.js')
                self.assertEqual(result['line'],256)

    def test_unchanged_file_and_no_syntax_error_remain_grader_failures(self):
        self.assertIsNone(self.check(changed=False))
        self.assertIsNone(self.check(syntax=False))
