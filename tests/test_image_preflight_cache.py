"""Keep immutable-image checks strict without repeating Docker startup per role."""
import subprocess
import unittest
from unittest.mock import patch

from trustrsi.integrations.flashrsi.runtime.validation import _check_codex_image, preflight_native_image


class ImagePreflightCacheTests(unittest.TestCase):
    def setUp(self):
        _check_codex_image.cache_clear()
        self.addCleanup(_check_codex_image.cache_clear)
        self.image = 'sha256:' + 'b' * 64

    def test_success_is_reused_only_for_the_same_immutable_image(self):
        with patch('trustrsi.integrations.flashrsi.runtime.validation.subprocess.run') as run:
            for _ in range(5):
                preflight_native_image(self.image, 'codex')
            self.assertEqual(run.call_count, 1)
            preflight_native_image('sha256:' + 'c' * 64, 'codex')
            self.assertEqual(run.call_count, 2)
            preflight_native_image(self.image, 'miniagent')
            self.assertEqual(run.call_count, 2)

    def test_timeout_and_missing_dependency_do_not_create_a_success(self):
        failures = (subprocess.TimeoutExpired('docker', 30),
                    subprocess.CalledProcessError(1, 'docker', stderr='missing tree_sitter'))
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                _check_codex_image.cache_clear()
                with patch('trustrsi.integrations.flashrsi.runtime.validation.subprocess.run',
                           side_effect=[failure, None]) as run:
                    message = 'timed out after 90 seconds' if isinstance(failure, subprocess.TimeoutExpired) else 'missing tree_sitter'
                    with self.assertRaisesRegex(RuntimeError, message):
                        preflight_native_image(self.image, 'codex')
                    preflight_native_image(self.image, 'codex')
                    self.assertEqual(run.call_count, 2)
                    self.assertEqual(run.call_args.kwargs['timeout'], 90)

    def test_cached_success_never_admits_a_tag_or_abbreviated_image(self):
        with patch('trustrsi.integrations.flashrsi.runtime.validation.subprocess.run') as run:
            preflight_native_image(self.image, 'codex')
            for image in ('latest', self.image[:-1], 'sha256:' + 'B' * 64):
                with self.subTest(image=image), self.assertRaises(ValueError):
                    preflight_native_image(image, 'codex')
            self.assertEqual(run.call_count, 1)
