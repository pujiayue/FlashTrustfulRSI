"""Bind a native Agent to a declared local environment with observable boundaries."""

from dataclasses import dataclass
from math import isfinite

from flashtrustfulrsi.benchmarks.dataset import TaskView
from flashtrustfulrsi.core.results import ComponentStatus, ExecutionReceipt, content_digest, require_identifier


@dataclass(frozen=True)
class Environment:
    name: str
    version: str
    run: object
    reset: object

    def __post_init__(self):
        require_identifier(self.name)
        if not self.version or not callable(self.run) or not callable(self.reset):
            raise ValueError('Environment requires versioned run and reset callbacks')


class BoundHarness:
    """Run each task in one private workspace; callbacks are trusted Python."""

    name = 'local-environment-binding'

    def __init__(self, algorithm_role, harness, native_adapter, environment, sandbox, *, timeout_seconds=3, services=None):
        require_identifier(algorithm_role)
        require_identifier(harness)
        if type(timeout_seconds) not in (int, float) or not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError('A finite positive task timeout is required')
        self.role, self.harness = algorithm_role, harness
        self.adapter, self.environment, self.sandbox = native_adapter, environment, sandbox
        self.timeout_seconds, self.services = timeout_seconds, services
        self._receipts = []

    @property
    def receipts(self):
        return tuple(self._receipts)

    def create_agent(self, config, native_adapter=None):
        return (native_adapter or self.adapter).create_agent(self.harness, config)

    def capabilities(self):
        return {'environment_reset': True, 'private_workspace': True, 'process_isolation': False,
                'tool_observation': False, 'memory_write': False}

    def fingerprint(self):
        return content_digest((self.role, self.harness, self.environment.name, self.environment.version,
                               self.sandbox.isolation, self.timeout_seconds, self.capabilities()))

    async def reset(self, task, workspace):
        await self.environment.reset(task, workspace)

    def bind_environment(self, agent, environment=None):
        if environment is not None and environment is not self.environment:
            raise ValueError('Create a new binding for each environment')

        async def rollout(pinned, task):
            visible = TaskView.from_task(task)
            if visible.environment != self.environment.name:
                raise ValueError('Task environment does not match the harness binding')

            async def execute(workspace):
                await self.reset(visible, workspace)
                return await self.environment.run(visible, workspace)

            try:
                result = await self.sandbox.run(execute, timeout_seconds=self.timeout_seconds)
            except Exception as error:
                self._save_receipt(visible.task_id, ComponentStatus.INCOMPLETE,
                             'timeout' if isinstance(error, TimeoutError) else 'environment_error')
                raise
            self._save_receipt(visible.task_id, ComponentStatus.OK)
            return result

        self.adapter.harnesses.bind_environment(agent, rollout)
        return agent

    def _save_receipt(self, task_id, status, category=None):
        receipt = ExecutionReceipt('environment-rollout', status, error_category=category)
        self._receipts.append(receipt)
        if self.services and self.services.evidence_ledger:
            store = self.services.artifact_store
            recorded = {**receipt.to_dict(), 'fingerprint': self.fingerprint(), 'task_id': task_id,
                        'isolation': self.sandbox.isolation,
                        'verified_capabilities': ('environment_reset', 'private_workspace')
                        if status == ComponentStatus.OK else ()}
            ref = store.put_json(recorded)
            identity = content_digest((self.fingerprint(), task_id, len(self._receipts)))
            self.services.evidence_ledger.append(identity, 'environment-rollout', refs=(ref,))
