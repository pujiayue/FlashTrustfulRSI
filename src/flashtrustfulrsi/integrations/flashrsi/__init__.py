"""FlashRSI compatibility facade with the original public import path."""

from .adapter import FlashRSIAdapter
from .compatibility import FlashRSICompatibilityError


native_adapter = FlashRSIAdapter()


def native_inventory():
    return native_adapter.inventory()


def create_benchmark(config, *, directory='.', component_root=None):
    return native_adapter.benchmarks.create(config, directory=directory, component_root=component_root)


__all__ = ['FlashRSIAdapter', 'FlashRSICompatibilityError', 'create_benchmark', 'native_inventory']
