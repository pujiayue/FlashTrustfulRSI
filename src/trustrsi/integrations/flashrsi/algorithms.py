"""Resolve and instantiate native algorithms while leaving selection native."""

from trustrsi.core.applicability import IncompatibleConfiguration

from .compatibility import native_registry


class AlgorithmAdapter:
    def __init__(self, runner=None):
        self._runner = runner

    def registry(self):
        return native_registry('_ALGORITHMS', self._runner)

    def create(self, name, config, *, target, worker, benchmark):
        registry = self.registry()
        if name not in registry:
            raise IncompatibleConfiguration(name, ['Unknown native FlashRSI algorithm'])
        return registry[name](config, target=target, worker=worker, benchmark=benchmark)

    @staticmethod
    def editable_scope(algorithm):
        return sorted(algorithm._evolve)
