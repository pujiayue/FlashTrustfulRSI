"""Composition boundary for the native objects used by FlashTrustfulRSI."""

from pathlib import Path

from .algorithms import AlgorithmAdapter
from .benchmarks import BenchmarkAdapter
from .compatibility import FlashRSICompatibilityError, native_symbol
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

    @classmethod
    def from_environment(cls, expected_commit=None):
        """Open a verified native checkout, optionally requiring an exact commit."""
        actual = cls.version(require_supported=True)
        if expected_commit is not None and actual.commit != expected_commit:
            raise FlashRSICompatibilityError(
                f'Expected FlashRSI commit {expected_commit}; imported {actual.commit} from {actual.checkout}'
            )
        return cls()

    def create_algorithm(self, name, config, *, target, worker, benchmark):
        return self.algorithms.create(name, config, target=target, worker=worker, benchmark=benchmark)

    def create_agent(self, name, config):
        return self.harnesses.create(name, config)

    def create_benchmark(self, config, *, directory='.', component_root=None):
        return self.benchmarks.create(config, directory=directory, component_root=component_root)

    def load_snapshot(self, path):
        return self.snapshots.load(path)

    def trajectory_record(self, trajectory):
        return self.records.encode(trajectory)

    def attach_event_observer(self, algorithm, native_dir, recorder):
        return self.events.capture(algorithm, native_dir, recorder)

    def runner_path(self):
        filename = self._runner.__file__ if self._runner is not None else native_symbol('flashrsi.runner', '__file__')
        return Path(filename).resolve()

    def inventory(self):
        return {key: {name: f'{cls.__module__}.{cls.__name__}' for name, cls in sorted(adapter.registry().items())}
                for key, adapter in (('algorithms', self.algorithms), ('benchmarks', self.benchmarks),
                                     ('harnesses', self.harnesses))}
