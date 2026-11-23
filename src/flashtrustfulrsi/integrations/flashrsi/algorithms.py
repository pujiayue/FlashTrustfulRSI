"""Resolve and instantiate native algorithms while leaving selection native."""

from .compatibility import native_registry


class AlgorithmAdapter:
    def __init__(self, runner=None):
        self._runner = runner

    def registry(self):
        return native_registry('_ALGORITHMS', self._runner)

    def create(self, name, config, *, target, worker, benchmark):
        return self.registry()[name](config, target=target, worker=worker, benchmark=benchmark)

    @staticmethod
    def editable_scope(algorithm):
        return sorted(algorithm._evolve)
