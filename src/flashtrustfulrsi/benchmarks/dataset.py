"""Versioned split views and private task-level oracle labels."""

from dataclasses import dataclass, replace
from types import MappingProxyType

from flashtrustfulrsi.core.permissions import Permission, PermissionSet
from flashtrustfulrsi.core.results import (ComponentStatus, JsonRecord, OracleResult, content_digest,
                                           require_digest, require_identifier)
from flashtrustfulrsi.protocols.holdout import task_key


@dataclass(frozen=True)
class TaskView(JsonRecord):
    schema = 'ftrsi.task-view.v1'
    task_id: str
    question: str
    environment: str | None

    def __post_init__(self):
        if not isinstance(self.task_id, str) or not self.task_id or not isinstance(self.question, str) or not self.question:
            raise ValueError('A task needs a nonempty identifier and question')

    @classmethod
    def from_task(cls, task):
        return cls(task.task_id, task.question, task.env)


@dataclass(frozen=True)
class DatasetManifest(JsonRecord):
    schema = 'ftrsi.dataset-manifest.v1'
    name: str
    version: str
    split: str
    task_ids: tuple[str, ...]
    task_order_hash: str
    content_hash: str
    label_policy: str = 'hidden'

    def __post_init__(self):
        require_identifier(self.name)
        require_digest(self.content_hash)
        if (not self.version or self.split not in ('train', 'dev', 'test') or self.label_policy != 'hidden' or
                len(set(self.task_ids)) != len(self.task_ids) or content_digest(self.task_ids) != self.task_order_hash):
            raise ValueError('Invalid dataset split, label policy or task order')


class PreparedDataset:
    def __init__(self, name, version, splits):
        require_identifier(name)
        if not version or set(splits) != {'train', 'dev', 'test'}:
            raise ValueError('Dataset needs a version and explicit train, dev and test roles')
        self.name, self.version = name, version
        self.splits = MappingProxyType({role: tuple(TaskView.from_task(task) for task in rows)
                                        for role, rows in splits.items()})
        seen_ids, seen_prompts = set(), set()
        for rows in self.splits.values():
            ids = {task.task_id for task in rows}
            prompts = {task_key(task) for task in rows}
            if len(ids) != len(rows) or ids & seen_ids or prompts & seen_prompts:
                raise ValueError('Dataset has duplicate task IDs or overlapping prompts across splits')
            seen_ids.update(ids)
            seen_prompts.update(prompts)

    def manifest(self, split):
        tasks = self.splits[split]
        ids = tuple(task.task_id for task in tasks)
        return DatasetManifest(self.name, self.version, split, ids, content_digest(ids), content_digest(tasks))


@dataclass(frozen=True)
class OracleContext:
    label: str
    dataset: DatasetManifest


@dataclass(frozen=True)
class OutcomeView:
    task_id: str
    output: str
    status: str


class OracleLabels:
    """Owned by the evaluator. Do not supply this object to a Worker or Harness."""

    def __init__(self, oracle_name, labels, manifest, tasks):
        require_identifier(oracle_name)
        if set(labels) - set(manifest.task_ids):
            raise ValueError('Oracle labels must belong to the declared split')
        tasks = tuple(tasks)
        if tuple(task.task_id for task in tasks) != manifest.task_ids or content_digest(tasks) != manifest.content_hash:
            raise ValueError('Oracle task rows do not match the manifest')
        self.oracle_name = oracle_name
        self.manifest = manifest
        self.labels = MappingProxyType(dict(labels))
        self.tasks = MappingProxyType({task.task_id: task for task in tasks})

    async def grade(self, oracle, task, trajectory, *, permissions=PermissionSet()):
        permissions.require({Permission.ACCESS_SENSITIVE_DATA})
        if oracle.name != self.oracle_name or trajectory.task is None or trajectory.task.task_id != task.task_id:
            raise ValueError('Oracle, task and trajectory must match the authorized evidence')
        if self.tasks.get(task.task_id) != task or TaskView.from_task(trajectory.task) != task:
            raise ValueError('Task identity is outside the authorized oracle split or has changed')
        if task.task_id not in self.labels or trajectory.status != 'finished':
            return OracleResult(oracle.name, oracle.version, ComponentStatus.INCOMPLETE,
                                rationale={'reason': 'Missing label or completed outcome'}, task_id=task.task_id)
        view = OutcomeView(task.task_id, trajectory.output, trajectory.status)
        result = await oracle.grade(task, view, OracleContext(self.labels[task.task_id], self.manifest))
        if not isinstance(result, OracleResult) or result.oracle_name != oracle.name or result.oracle_version != oracle.version:
            raise TypeError('Oracle output must identify the registered oracle version')
        if result.task_id not in (None, task.task_id):
            raise ValueError('Oracle output changed the authorized task identity')
        return replace(result, task_id=task.task_id)
