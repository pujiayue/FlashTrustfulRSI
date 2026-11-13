from dataclasses import dataclass, field
from collections.abc import Mapping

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
