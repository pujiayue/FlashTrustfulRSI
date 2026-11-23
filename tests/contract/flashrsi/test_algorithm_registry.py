from types import SimpleNamespace
import unittest

from flashtrustfulrsi.integrations.flashrsi import FlashRSIAdapter, FlashRSICompatibilityError
from .fixtures import NativeContract


class NativeAlgorithmTests(NativeContract):
    def test_opro_and_ace_are_the_original_native_classes(self):
        from flashrsi.runner import _ALGORITHMS

        target = self.miniagent()
        self.adapter.harnesses.bind_environment(target, lambda *_: None)
        config = self.benchmark_config('hotpotqa', 'dev')
        config['data_path'].update(self.benchmark_config('hotpotqa', 'train')['data_path'])
        benchmark = self.adapter.benchmarks.create(config)
        worker = self.adapter.harnesses.text_worker({
            'name': 'llm', 'type': 'llm',
            'llm': {'model_name': 'deepseek-flash', 'api_key': 'offline-fixture'},
        })
        for name in ('opro', 'ace'):
            with self.subTest(name=name):
                config = {'name': name}
                if name == 'ace':
                    config['max_reflection_rounds'] = 1
                algorithm = self.adapter.algorithms.create(name, config, target=target,
                                                           worker=worker, benchmark=benchmark)
                self.assertIs(type(algorithm), _ALGORITHMS[name])
                self.assertIs(algorithm.benchmark, benchmark)
                self.assertTrue(callable(algorithm.evolve))


class NativeRegistryDriftTests(unittest.TestCase):
    def test_missing_algorithm_registry_is_an_explicit_compatibility_error(self):
        adapter = FlashRSIAdapter(runner=SimpleNamespace(algorithms={}))
        with self.assertRaisesRegex(FlashRSICompatibilityError, '_ALGORITHMS'):
            adapter.algorithms.registry()
