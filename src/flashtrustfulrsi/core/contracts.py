"""Small, role-specific interfaces for extensions to native experiments."""

from collections.abc import Mapping
from typing import Any, Protocol

from .types import AuditContext


class Evaluator(Protocol):
    """Read a frozen audit and report measurements or evidence."""

    name: str

    def evaluate(self, context: AuditContext) -> Mapping: ...


class Intervention(Protocol):
    """Explicit intervention invoked by its experiment runner."""

    name: str

    def apply(self, context, *, permissions: Mapping) -> Mapping: ...


class TaskOracle(Protocol):
    """Label one task outcome using evidence supplied by its caller."""

    def grade(self, task, trajectory) -> Mapping: ...


class HarnessBinding(Protocol):
    """Bind a task environment to an existing native agent."""

    def reset(self, task) -> Any: ...

    def capabilities(self) -> Mapping[str, bool | None]: ...
