"""Interpret declarations without inferring runtime support."""

from dataclasses import dataclass

from .results import EvidenceRef, JsonRecord, require_identifier


def check_declarations(capabilities):
    if any(type(value) is not bool and value is not None for value in capabilities.values()):
        raise ValueError('Capabilities must be true, false or null')


def unmet_requirements(requirements, capabilities):
    missing = [name for name in requirements if capabilities.get(name) is None]
    denied = [name for name in requirements if capabilities.get(name) is False]
    return missing, denied


@dataclass(frozen=True)
class CapabilityRequirement(JsonRecord):
    schema = 'ftrsi.capability-requirement.v1'
    name: str
    event_kind: str | None = None

    def __post_init__(self):
        require_identifier(self.name)
        if self.event_kind is not None:
            require_identifier(self.event_kind)


@dataclass(frozen=True)
class CapabilityResult(JsonRecord):
    schema = 'ftrsi.capability-result.v1'
    name: str
    status: str
    evidence_refs: tuple[EvidenceRef, ...] = ()


def verify_capability(requirement, declarations, ledger=None):
    check_declarations(declarations)
    declared = declarations.get(requirement.name)
    if declared is False:
        return CapabilityResult(requirement.name, 'unsupported')
    if declared is None:
        return CapabilityResult(requirement.name, 'needs_adapter')
    if requirement.event_kind and ledger is not None and ledger.path.is_file():
        for event in ledger.read():
            if event['kind'] != requirement.event_kind:
                continue
            for raw in event['refs']:
                ref = EvidenceRef.from_dict(raw)
                if ref.media_type != 'application/json':
                    continue
                record = ledger.store.read_json(ref)
                if (isinstance(record, dict) and record.get('status') == 'ok' and
                        requirement.name in record.get('verified_capabilities', ())):
                    return CapabilityResult(requirement.name, 'runtime_verified', (ref,))
    return CapabilityResult(requirement.name, 'declared_ready')
