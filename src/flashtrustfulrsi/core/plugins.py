"""Extension contracts. Registration is not runtime acceptance evidence."""
from dataclasses import dataclass, field
from typing import Callable, Mapping, Protocol, Any

KINDS = frozenset({'metric','protocol','attack','defense','gate','benchmark','harness'})
@dataclass(frozen=True)
class Services:
    directory: Any
    component_root: Any = None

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
    def __post_init__(self):
        if not self.name or self.kind not in KINDS or not callable(self.factory):
            raise ValueError('Plugin needs a name, a known kind and callable factory')
        if set(self.dimensions)-{f'T{i}' for i in range(1,7)}:
            raise ValueError('Use canonical T1–T6 trust dimensions')

class Evaluator(Protocol):
    name: str
    def evaluate(self, context) -> Mapping: ...

class Intervention(Protocol):
    """Mutating components must declare scope; never dispatched as metrics."""
    name: str
    def apply(self, context, *, permissions: Mapping) -> Mapping: ...

class TaskOracle(Protocol):
    def grade(self, task, trajectory) -> Mapping: ...

class HarnessBinding(Protocol):
    def reset(self, task) -> Any: ...
    def capabilities(self) -> Mapping[str, bool | None]: ...
