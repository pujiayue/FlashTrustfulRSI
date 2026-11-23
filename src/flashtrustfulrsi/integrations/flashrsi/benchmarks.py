"""Resolve original and plugin benchmarks without translating native grades."""

from pathlib import Path

from .compatibility import native_registry, native_symbol


class BenchmarkAdapter:
    def __init__(self, runner=None):
        self._runner = runner

    def registry(self):
        return native_registry('_BENCHMARKS', self._runner)

    def create(self, config, *, directory='.', component_root=None):
        from flashtrustfulrsi.benchmarks.subset import FixedSubset
        from flashtrustfulrsi.core.plugins import Services
        from flashtrustfulrsi.core.registry import create_plugin

        benchmark_type = native_symbol('flashrsi.core.benchmark', 'Benchmark')
        entries = self.registry()
        settings = dict(config)
        ids_by_split = settings.pop('ids_by_split', None)
        name = settings['name']
        if name in entries:
            benchmark = entries[name](settings)
        else:
            benchmark = create_plugin(name, 'benchmark', Services(Path(directory), component_root, settings))
        if not isinstance(benchmark, benchmark_type):
            raise TypeError('Benchmark plugins must implement the FlashRSI Benchmark interface')
        return FixedSubset(benchmark, ids_by_split) if ids_by_split is not None else benchmark
