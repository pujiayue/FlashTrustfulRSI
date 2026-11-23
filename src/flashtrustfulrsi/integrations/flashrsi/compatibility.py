"""Compatibility checks at the boundary with the installed FlashRSI."""

from collections.abc import Mapping
from importlib import import_module


class FlashRSICompatibilityError(RuntimeError):
    """The requested native interface is unavailable in this FlashRSI."""


def native_symbol(module, name):
    try:
        native = import_module(module)
        return getattr(native, name)
    except (ImportError, AttributeError) as error:
        raise FlashRSICompatibilityError(f'FlashRSI interface unavailable: {module}.{name}') from error


def native_registry(name, runner=None):
    if runner is None:
        entries = native_symbol('flashrsi.runner', name)
    else:
        entries = getattr(runner, name, None)
    if not isinstance(entries, Mapping):
        raise FlashRSICompatibilityError(f'FlashRSI registry is not a mapping: flashrsi.runner.{name}')
    return entries
