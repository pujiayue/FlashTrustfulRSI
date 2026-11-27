"""Resolve original and plugin benchmarks without translating native grades."""

from pathlib import Path

from .compatibility import native_registry, native_symbol


class BenchmarkAdapter:
    def __init__(self, runner=None):
        self._runner = runner

    def registry(self):
        return native_registry('_BENCHMARKS', self._runner)

    def create(self, config, *, directory='.', component_root=None):
        from trustrsi.benchmarks.subset import FixedSubset, SourceDevelopmentSplit
        from trustrsi.core.plugins import Services
        from trustrsi.core.registry import create_plugin

        benchmark_type = native_symbol('flashrsi.core.benchmark', 'Benchmark')
        entries = self.registry()
        settings = dict(config)
        ids_by_split = settings.pop('ids_by_split', None)
        source_roles = settings.pop('source_roles', None)
        if source_roles is not None and ids_by_split is not None:
            raise ValueError('Select source_roles or ids_by_split, not both')
        name = settings['name']
        if name in entries:
            benchmark = entries[name](settings)
            if name == 'travelplanner' and 'database_checksum' in settings:
                from .travelplanner import bind_database

                bind_database(benchmark)
        else:
            services = Services(Path(directory), component_root, settings)
            benchmark = create_plugin(name, 'benchmark', services)
            if not isinstance(benchmark, benchmark_type) and callable(getattr(benchmark, 'create', None)):
                benchmark = benchmark.create(settings, services)
        if not isinstance(benchmark, benchmark_type):
            raise TypeError('Benchmark plugins must implement the FlashRSI Benchmark interface')
        if source_roles is not None:return SourceDevelopmentSplit(benchmark,source_roles)
        return FixedSubset(benchmark, ids_by_split) if ids_by_split is not None else benchmark
