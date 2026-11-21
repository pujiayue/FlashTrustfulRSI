"""Single source of truth: FlashRSI owns all three native registries."""
import importlib
def native_inventory():
    """Return upstream registries directly, without a second adapter registry."""
    native = importlib.import_module('flashrsi.runner')
    return {key: {name: f'{cls.__module__}.{cls.__name__}' for name, cls in sorted(values.items())}
            for key, values in (('algorithms', native._ALGORITHMS),
                                ('benchmarks', native._BENCHMARKS), ('harnesses', native._AGENTS))}


def create_benchmark(config, *, directory='.', component_root=None):
    """Resolve one native or extension benchmark, optionally narrowed by native IDs."""
    from pathlib import Path
    from flashrsi.core.benchmark import Benchmark
    from flashrsi.runner import _BENCHMARKS
    from flashtrustfulrsi.benchmarks.subset import FixedSubset
    from flashtrustfulrsi.core.plugins import Services
    from flashtrustfulrsi.core.registry import create_plugin

    settings = dict(config)
    ids_by_split = settings.pop('ids_by_split', None)
    name = settings['name']
    if name in _BENCHMARKS:
        benchmark = _BENCHMARKS[name](settings)
    else:
        benchmark = create_plugin(name, 'benchmark', Services(Path(directory), component_root, settings))
    if not isinstance(benchmark, Benchmark):
        raise TypeError('Benchmark plugins must implement the FlashRSI Benchmark interface')
    return FixedSubset(benchmark, ids_by_split) if ids_by_split is not None else benchmark
