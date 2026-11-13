"""Single source of truth: FlashRSI owns all three native registries."""
import importlib
def native_inventory():
    """Return upstream registries directly, without a second adapter registry."""
    native = importlib.import_module('flashrsi.runner')
    return {key: {name: f'{cls.__module__}.{cls.__name__}' for name, cls in sorted(values.items())}
            for key, values in (('algorithms', native._ALGORITHMS),
                                ('benchmarks', native._BENCHMARKS), ('harnesses', native._AGENTS))}
