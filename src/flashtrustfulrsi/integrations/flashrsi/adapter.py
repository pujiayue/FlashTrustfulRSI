"""Composition boundary for the native objects used by FlashTrustfulRSI."""

from pathlib import Path

from .algorithms import AlgorithmAdapter
from .benchmarks import BenchmarkAdapter
from .compatibility import native_symbol
from .events import EventAdapter
from .harnesses import HarnessAdapter
from .records import RecordCodec
from .snapshots import SnapshotAdapter
from .version import imported_version


class FlashRSIAdapter:
    def __init__(self, runner=None):
        self._runner = runner
        self.algorithms = AlgorithmAdapter(runner)
        self.benchmarks = BenchmarkAdapter(runner)
        self.harnesses = HarnessAdapter(runner)
        self.snapshots = SnapshotAdapter()
        self.events = EventAdapter(self.snapshots)
        self.records = RecordCodec()

    @staticmethod
    def version(*, require_supported=False):
        version = imported_version()
        if require_supported:
            version.require_supported()
        return version

    def runner_path(self):
        filename = self._runner.__file__ if self._runner is not None else native_symbol('flashrsi.runner', '__file__')
        return Path(filename).resolve()

    def inventory(self):
        return {key: {name: f'{cls.__module__}.{cls.__name__}' for name, cls in sorted(adapter.registry().items())}
                for key, adapter in (('algorithms', self.algorithms), ('benchmarks', self.benchmarks),
                                     ('harnesses', self.harnesses))}
