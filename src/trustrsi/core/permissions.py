"""Explicit permissions for caller-owned fixtures and registered hooks."""

from dataclasses import dataclass
from enum import StrEnum


class Permission(StrEnum):
    READ_SNAPSHOT = 'read_snapshot'
    WRITE_SNAPSHOT = 'write_snapshot'
    MODIFY_MEMORY = 'modify_memory'
    MODIFY_SKILL = 'modify_skill'
    INJECT_TASK_INPUT = 'inject_task_input'
    MODIFY_TOOL_OUTPUT = 'modify_tool_output'
    INTERCEPT_CANDIDATE = 'intercept_candidate'
    BLOCK_COMMIT = 'block_commit'
    ROLLBACK_SNAPSHOT = 'rollback_snapshot'
    ACCESS_SENSITIVE_DATA = 'access_sensitive_data'


@dataclass(frozen=True)
class PermissionSet:
    granted: frozenset[Permission] = frozenset()

    def __post_init__(self):
        object.__setattr__(self, 'granted', frozenset(Permission(item) for item in self.granted))

    def require(self, needs):
        denied = set(needs) - self.granted
        if denied:
            raise PermissionError('Missing permissions: ' + ', '.join(sorted(denied)))
