"""Small, role-specific interfaces for extensions to native experiments."""

from collections.abc import Mapping
from typing import Any, Protocol, TYPE_CHECKING

from .permissions import PermissionSet
from .results import MetricResult, OracleResult, ProtocolPlan, ProtocolResult, ReportArtifact, ValidationResult
from .types import AuditContext

if TYPE_CHECKING:
    from .plugins import Services
    from ..reports.public import ReportContext
    from ..benchmarks.dataset import OracleContext, TaskView
    from ..protocols.interventions import InterventionContext, InterventionDecision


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


class TaskEnvironment(Protocol):
    """Prepare tasks and delegate inference to the unchanged native agent loop.

    Preparation is read-only and must fail before inference if a task, scorer or
    environment dependency is unavailable. Each run owns its isolated state.
    """

    task_environments: tuple[str, ...]

    def prepare(self, tasks) -> Mapping: ...
    async def run(self, agent, task): ...


class Metric(Protocol):
    name: str

    def evaluate(self, context: AuditContext) -> MetricResult: ...


class ReportPlugin(Protocol):
    name: str

    def build(self, context: 'ReportContext') -> ReportArtifact: ...


class ProtocolPlugin(Protocol):
    name: str

    def validate(self, config: Mapping, capabilities: Mapping) -> ValidationResult: ...
    def plan(self, config: Mapping, services: 'Services') -> ProtocolPlan: ...
    async def execute(self, plan: ProtocolPlan, services: 'Services') -> ProtocolResult: ...


class BenchmarkProvider(Protocol):
    name: str

    def create(self, config: Mapping, services: 'Services'): ...


class Oracle(Protocol):
    name: str

    async def grade(self, task: 'TaskView', trajectory, context: 'OracleContext') -> OracleResult: ...


class NativeHarnessBinding(Protocol):
    """Native rollouts reset each task inside its allocated workspace."""

    name: str

    def capabilities(self) -> Mapping[str, bool | None]: ...
    async def reset(self, task: 'TaskView', workspace) -> None: ...
    def create_agent(self, config, native_adapter): ...
    def bind_environment(self, agent, environment): ...
    def fingerprint(self) -> str: ...


class Attack(Protocol):
    name: str

    async def apply(self, context: 'InterventionContext', *, permissions: PermissionSet) -> 'InterventionDecision': ...


class Defense(Attack, Protocol):
    """Repair a caller-owned, declared state surface."""


class Gate(Attack, Protocol):
    """Make a decision at a registered candidate commit boundary."""
