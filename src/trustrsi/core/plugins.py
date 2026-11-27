"""Extension contracts. Registration is not runtime acceptance evidence."""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Any
from .contracts import Evaluator, HarnessBinding, Intervention, TaskOracle
from .permissions import Permission
from .taxonomy import canonical_dimensions

KINDS = frozenset({'metric','report','protocol','attack','defense','gate','benchmark','harness','oracle','environment'})
@dataclass(frozen=True)
class Services:
    directory: Any
    component_root: Any = None
    config: Mapping = field(default_factory=dict)
    artifact_store: Any = None
    evidence_ledger: Any = None
    runtime: Any = None
    benchmark_factory: Callable | None = None
    harness_factory: Callable | None = None
    logger: Any = None
    native_benchmarks: tuple[Any, ...] = ()

    @classmethod
    def for_run(cls, directory, **services):
        from trustrsi.evidence.store import ArtifactStore, EvidenceLedger

        directory = Path(directory)
        store = ArtifactStore(directory / 'artifacts')
        return cls(directory, artifact_store=store,
                   evidence_ledger=EvidenceLedger(directory / 'events.jsonl', store), **services)

@dataclass(frozen=True)
class PluginSpec:
    name: str
    kind: str
    factory: Callable
    papers: tuple[str, ...] = ()
    dimensions: tuple[str, ...] = ()
    stages: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    scope: str = ''
    runtime_status: str = 'unverified'
    api_version: int = 1
    component_version: str = ''
    optional_dependencies: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    def __post_init__(self):
        if not self.name or self.kind not in KINDS or not callable(self.factory):
            raise ValueError('Plugin needs a name, a known kind and callable factory')
        object.__setattr__(self, 'dimensions', canonical_dimensions(self.dimensions))
        permissions = tuple(Permission(name) for name in self.permissions)
        if permissions and self.kind not in ('attack', 'defense', 'gate', 'oracle'):
            raise ValueError('Only active or oracle plugins can declare permissions')
        object.__setattr__(self, 'permissions', permissions)
