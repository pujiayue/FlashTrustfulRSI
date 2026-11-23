import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from flashtrustfulrsi.integrations.flashrsi import FlashRSICompatibilityError
from flashtrustfulrsi.integrations.flashrsi.version import imported_version
from .fixtures import NativeContract


class VersionTests(NativeContract):
    def test_actual_imported_git_identity(self):
        expected = os.environ.get('FTRSI_CONTRACT_COMMIT')
        version = self.adapter.version(require_supported=bool(expected))
        self.assertTrue(version.package_file.is_file())
        if expected:
            self.assertEqual(version.commit, expected)
        if version.commit:
            actual = subprocess.check_output(['git', '-C', str(version.checkout), 'rev-parse', 'HEAD'], text=True)
            self.assertEqual(version.commit, actual.strip())


class ExportedVersionTests(unittest.TestCase):
    @patch('flashtrustfulrsi.integrations.flashrsi.version.import_module')
    def test_source_export_does_not_inherit_application_git_identity(self, import_native):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            import_native.return_value = SimpleNamespace(__file__=str(Path(folder) / 'flashrsi/__init__.py'))
            version = imported_version()
            self.assertIsNone(version.commit)
            self.assertIsNone(version.supported)
            with self.assertRaisesRegex(FlashRSICompatibilityError, 'Git identity unavailable'):
                version.require_supported()
