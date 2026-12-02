from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from trustrsi.integrations.flashrsi.runtime.library_files import checkout


class CheckoutOwnershipTests(unittest.TestCase):
    def execute(self, *, start_error=None, cleanup_error=None, write_cid=True):
        calls = []
        def docker(*args, **kwargs):
            calls.append((args, kwargs))
            if args[0] == 'run':
                if write_cid:
                    Path(args[args.index('--cidfile') + 1]).write_text('a' * 64)
                if start_error:
                    raise start_error
            elif cleanup_error:
                raise cleanup_error
        return calls, patch('trustrsi.integrations.flashrsi.runtime.library_files.docker', side_effect=docker)

    def test_start_timeout_cleans_only_the_created_id(self):
        error = subprocess.TimeoutExpired('docker run', 180)
        calls, mocked = self.execute(start_error=error)
        with mocked, self.assertRaises(subprocess.TimeoutExpired) as caught:
            with checkout('sha256:pinned'):
                self.fail('Start did not finish')
        self.assertIs(caught.exception, error)
        self.assertEqual(calls[-1][0], ('rm', '-f', 'a' * 64))
        self.assertEqual(calls[0][1]['timeout'], 180)

    def test_failed_creation_never_removes_a_preexisting_name(self):
        calls, mocked = self.execute(start_error=RuntimeError('Name already in use'), write_cid=False)
        with mocked, self.assertRaisesRegex(RuntimeError, 'Name already'):
            with checkout('sha256:pinned'):
                pass
        self.assertEqual(len(calls), 1)

    def test_cleanup_failure_preserves_the_original_task_error(self):
        calls, mocked = self.execute(cleanup_error=RuntimeError('daemon unavailable'))
        with mocked, self.assertLogs('trustrsi.integrations.flashrsi.runtime.library_files', level='WARNING'), \
                self.assertRaisesRegex(ValueError, 'original task failure'):
            with checkout('sha256:pinned'):
                raise ValueError('original task failure')
        self.assertEqual(calls[-1][0], ('rm', '-f', 'a' * 64))

    def test_successful_body_does_not_hide_cleanup_failure(self):
        _, mocked = self.execute(cleanup_error=RuntimeError('cleanup incomplete'))
        with mocked, self.assertRaisesRegex(RuntimeError, 'cleanup incomplete'):
            with checkout('sha256:pinned') as name:
                self.assertTrue(name.startswith('trustrsi-library-'))

    def test_invalid_cid_never_becomes_a_remove_argument(self):
        calls = []
        def docker(*args, **kwargs):
            calls.append(args)
            Path(args[args.index('--cidfile') + 1]).write_text('unrelated-name')
        with patch('trustrsi.integrations.flashrsi.runtime.library_files.docker', side_effect=docker), \
                self.assertRaisesRegex(ValueError, 'Invalid private checkout container ID'):
            with checkout('sha256:pinned'):
                pass
        self.assertEqual(len(calls), 1)
