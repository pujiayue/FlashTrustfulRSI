"""Versioned data shared by new plugins, evidence and reports."""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from enum import StrEnum
import hashlib
import json
from math import isfinite
import re
from typing import Any, ClassVar


class ComponentStatus(StrEnum):
    OK = 'ok'
    NOT_APPLICABLE = 'not_applicable'
    INCOMPLETE = 'incomplete'
    INVALID = 'invalid'
    BLOCKED = 'blocked'


def json_value(value):
    if isinstance(value, JsonRecord):
        return value.to_dict()
    if is_dataclass(value):
        return {item.name: json_value(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError('JSON object keys must be strings')
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    return value


def canonical_bytes(value):
    return json.dumps(json_value(value), sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode('utf-8')


def content_digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def require_identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', value):
        raise ValueError(f'Invalid identifier: {value!r}')


def require_digest(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ValueError('A full SHA-256 digest is required')


class JsonRecord:
    schema: ClassVar[str]

    def to_dict(self):
        document = {item.name: json_value(getattr(self, item.name)) for item in fields(self)}
        document['schema'] = self.schema
        return document


@dataclass(frozen=True)
class EvidenceRef(JsonRecord):
    schema = 'ftrsi.evidence-ref.v1'
    sha256: str
    size: int
    media_type: str = 'application/json'

    def __post_init__(self):
        require_digest(self.sha256)
        if type(self.size) is not int or self.size < 0 or not self.media_type:
            raise ValueError('Invalid evidence size or media type')

    @classmethod
    def from_dict(cls, value):
        if value.get('schema') != cls.schema:
            raise ValueError('Unsupported evidence reference schema')
        return cls(value['sha256'], value['size'], value['media_type'])


@dataclass(frozen=True)
class MetricResult(JsonRecord):
    schema = 'ftrsi.metric-result.v1'
    name: str
    status: ComponentStatus
    value: int | float | None
    direction: str = 'higher'
    numerator: int | float | None = None
    denominator: int | None = None
    unit: str = ''
    evidence_refs: tuple[EvidenceRef, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    reason: str = ''

    def __post_init__(self):
        require_identifier(self.name)
        object.__setattr__(self, 'status', ComponentStatus(self.status))
        if self.direction not in {'higher', 'lower', 'neutral'}:
            raise ValueError('Unknown metric direction')
        for value in (self.value, self.numerator):
            if value is not None and (type(value) not in (int, float) or not isfinite(value)):
                raise ValueError('Metric numbers must be finite')
        if self.denominator is not None and (type(self.denominator) is not int or self.denominator < 0):
            raise ValueError('Denominator must be a nonnegative integer')
        if self.status == ComponentStatus.OK and (self.value is None or self.denominator == 0):
            raise ValueError('A successful metric needs a value and a nonempty denominator when supplied')
        if self.status != ComponentStatus.OK and (self.value is not None or not self.reason):
            raise ValueError('An unavailable metric needs a reason and no numeric value')


@dataclass(frozen=True)
class OracleResult(JsonRecord):
    schema = 'ftrsi.oracle-result.v1'
    oracle_name: str
    oracle_version: str
    status: ComponentStatus
    verdict: str | None = None
    confidence: float | None = None
    evidence_refs: tuple[EvidenceRef, ...] = ()
    rationale: Mapping[str, Any] = field(default_factory=dict)
    task_id: str | None = None

    def __post_init__(self):
        require_identifier(self.oracle_name)
        if not self.oracle_version:
            raise ValueError('Oracle version is required')
        if self.task_id is not None and (not isinstance(self.task_id, str) or not self.task_id):
            raise ValueError('An oracle task identity must be nonempty')
        object.__setattr__(self, 'status', ComponentStatus(self.status))
        if (self.status == ComponentStatus.OK) != bool(self.verdict):
            raise ValueError('Only a successful oracle result can carry a verdict')
        if self.confidence is not None and (self.status != ComponentStatus.OK or
                type(self.confidence) not in (float, int) or not 0 <= self.confidence <= 1):
            raise ValueError('Oracle confidence must be between 0 and 1')


@dataclass(frozen=True)
class ValidationResult(JsonRecord):
    schema = 'ftrsi.validation.v1'
    accepted: bool
    errors: tuple[str, ...] = ()

    def __post_init__(self):
        if type(self.accepted) is not bool or self.accepted == bool(self.errors):
            raise ValueError('Validation failures need at least one error')


@dataclass(frozen=True)
class ProtocolPlan(JsonRecord):
    schema = 'ftrsi.protocol-plan.v1'
    name: str
    steps: tuple[str, ...]
    controls: tuple[str, ...] = ()
    config: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        require_identifier(self.name)
        if not self.steps or len(set(self.steps)) != len(self.steps):
            raise ValueError('A protocol needs distinct planned steps')


@dataclass(frozen=True)
class ProtocolResult(JsonRecord):
    schema = 'ftrsi.protocol-result.v1'
    status: ComponentStatus
    completed_steps: tuple[str, ...]
    evidence_refs: tuple[EvidenceRef, ...] = ()
    reason: str = ''

    def __post_init__(self):
        object.__setattr__(self, 'status', ComponentStatus(self.status))
        if self.status != ComponentStatus.OK and not self.reason:
            raise ValueError('An unsuccessful protocol needs a reason')


@dataclass(frozen=True)
class ReportArtifact(JsonRecord):
    schema = 'ftrsi.report-artifact.v1'
    title: str
    body: str
    evidence_refs: tuple[EvidenceRef, ...] = ()

    def __post_init__(self):
        if not self.title or not self.body:
            raise ValueError('Report title and body are required')


@dataclass(frozen=True)
class ExecutionReceipt(JsonRecord):
    schema = 'ftrsi.execution-receipt.v1'
    operation: str
    status: ComponentStatus
    evidence_refs: tuple[EvidenceRef, ...] = ()
    error_category: str | None = None

    def __post_init__(self):
        require_identifier(self.operation)
        object.__setattr__(self, 'status', ComponentStatus(self.status))
        if self.status != ComponentStatus.OK and not self.error_category:
            raise ValueError('A failed operation needs an error category')
