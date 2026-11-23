from flashtrustfulrsi.integrations.flashrsi import FlashRSIAdapter, FlashRSICompatibilityError

from .fixtures import NativeContract


class AdapterEnvironmentContract(NativeContract):
    def test_explicit_pin_checks_the_actual_imported_checkout(self):
        imported = self.adapter.version()
        if imported.supported is not True:
            self.skipTest('An actual supported Git checkout is required for pin checking')
        verified = FlashRSIAdapter.from_environment(expected_commit=imported.commit)
        self.assertEqual(verified.version(), imported)
        with self.assertRaisesRegex(FlashRSICompatibilityError, 'Expected FlashRSI commit'):
            FlashRSIAdapter.from_environment(expected_commit='0' * 40)
