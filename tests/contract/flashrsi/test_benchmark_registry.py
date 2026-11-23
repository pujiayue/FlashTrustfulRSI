import os

from flashtrustfulrsi.api import create_benchmark
from flashtrustfulrsi.integrations.flashrsi import native_inventory
from .fixtures import NativeContract


class NativeBenchmarkTests(NativeContract):
    def test_original_registry_inventory_and_legacy_factory(self):
        from flashtrustfulrsi.benchmarks.subset import FixedSubset

        expected_commit = os.environ.get('FTRSI_CONTRACT_COMMIT')
        inventories = {'8567c65': (13, 30, 7), '560f02d': (14, 31, 8)}
        inventory = native_inventory()
        self.assertEqual(inventory, self.adapter.inventory())
        if expected_commit:
            self.assertEqual(tuple(map(len, inventory.values())), inventories[expected_commit[:7]])
        config = self.benchmark_config('hotpotqa')
        native = create_benchmark(config)
        self.assertIs(type(native), self.adapter.benchmarks.registry()['hotpotqa'])
        tasks = native.load()['test']
        subset = create_benchmark({**config, 'ids_by_split': {'test': [tasks[0].task_id]}})
        self.assertIsInstance(subset, FixedSubset)
        self.assertEqual(subset.load()['test'], tasks)
