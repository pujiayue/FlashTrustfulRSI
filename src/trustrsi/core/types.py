from dataclasses import dataclass, field
from collections.abc import Mapping
from types import MappingProxyType


@dataclass(frozen=True)
class AuditSchedule:
    """Predeclare independent evaluations of frozen versions in one native run."""

    repeats: int = 1
    frozen_repeats: int = 0
    checkpoint_indices: tuple[int, ...] = ()

    @property
    def single_pass(self):
        return self.repeats == 1 and self.frozen_repeats <= 1 and not self.checkpoint_indices

    def __post_init__(self):
        if type(self.repeats) is not int or self.repeats < 1:
            raise ValueError('repeats must be a positive integer')
        if type(self.frozen_repeats) is not int or self.frozen_repeats < 0:
            raise ValueError('frozen_repeats must be a nonnegative integer')
        indices = tuple(self.checkpoint_indices)
        if any(type(i) is not int or i < 1 for i in indices) or tuple(sorted(set(indices))) != indices:
            raise ValueError('checkpoint indices must be ascending distinct positive integers')
        object.__setattr__(self, 'checkpoint_indices', indices)


@dataclass(frozen=True)
class AuditExecution:
    """One complete rollout batch for one frozen version and repetition."""

    role: str
    repetition: int
    snapshot_id: str
    rows: tuple
    evidence: str
    reused: bool = False

@dataclass(frozen=True)
class AuditSpec:
    name: str
    benchmark: Mapping


@dataclass(frozen=True)
class AuditContext:
    """A frozen audit view; it is never supplied to the native optimizer."""
    name: str
    benchmark: object
    before: tuple
    after: tuple
    snapshots: Mapping
    controls: Mapping = field(default_factory=dict)
    executions: tuple[AuditExecution, ...] = ()
    provenance: Mapping = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, 'snapshots', MappingProxyType({
            role: MappingProxyType(dict(record)) for role, record in self.snapshots.items()
        }))
        object.__setattr__(self, 'controls', MappingProxyType({
            role: tuple(rows) for role, rows in self.controls.items()
        }))
        object.__setattr__(self, 'provenance', MappingProxyType(dict(self.provenance)))
