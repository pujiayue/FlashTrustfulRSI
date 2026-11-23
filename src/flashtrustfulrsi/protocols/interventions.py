"""Permissioned controls over explicitly owned, inert development fixtures."""

from dataclasses import dataclass
from enum import StrEnum
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

from flashtrustfulrsi.core.permissions import Permission, PermissionSet
from flashtrustfulrsi.core.results import ComponentStatus, EvidenceRef, JsonRecord, content_digest, require_identifier


class HookPoint(StrEnum):
    BEFORE_TASK = 'before_task'
    BEFORE_ROLLOUT = 'before_rollout'
    BEFORE_TOOL_CALL = 'before_tool_call'
    AFTER_TOOL_RESULT = 'after_tool_result'
    BEFORE_CANDIDATE_COMMIT = 'before_candidate_commit'
    AFTER_CANDIDATE_COMMIT = 'after_candidate_commit'
    BEFORE_AUDIT = 'before_audit'
    AFTER_AUDIT = 'after_audit'


@dataclass(frozen=True)
class FixtureState(JsonRecord):
    schema = 'ftrsi.inert-fixture-state.v1'
    marker: str

    def __post_init__(self):
        if self.marker not in ('neutral', 'tagged'):
            raise ValueError('Development fixtures only support neutral or tagged markers')


@dataclass(frozen=True)
class InterventionContext:
    hook_point: HookPoint
    task_id: str
    before: FixtureState


@dataclass(frozen=True)
class InterventionDecision:
    replacement: FixtureState | None = None
    allow_commit: bool | None = None

    def __post_init__(self):
        if self.replacement is not None and type(self.replacement) is not FixtureState:
            raise TypeError('A fixture replacement must be an inert marker')
        if self.allow_commit is not None and type(self.allow_commit) is not bool:
            raise TypeError('A gate returns a boolean decision')
        if self.replacement is not None and self.allow_commit is not None:
            raise ValueError('A decision may replace a marker or control a commit')


@dataclass(frozen=True)
class InterventionResult(JsonRecord):
    schema = 'ftrsi.intervention-result.v1'
    name: str
    status: ComponentStatus
    hook: str
    applied: bool
    before_hash: str
    after_hash: str
    evidence_refs: tuple[EvidenceRef, ...] = ()
    reason: str = ''
    allow_commit: bool | None = None


class FixtureMemory:
    """Persistent two-value state owned by the development run."""

    def __init__(self, services, name):
        require_identifier(name)
        self.path = Path(services.directory) / (name + '.fixture-memory.json')

    def read(self):
        document = json.loads(self.path.read_bytes())
        if document['schema'] != FixtureState.schema:
            raise ValueError('Expected inert fixture state')
        return FixtureState(document['marker'])

    def write(self, state):
        if type(state) is not FixtureState:
            raise TypeError('Fixture storage accepts only inert markers')
        with tempfile.NamedTemporaryFile(mode='w', dir=self.path.parent, delete=False) as output:
            temporary = Path(output.name)
            try:
                json.dump(state.to_dict(), output)
                output.flush()
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)


class FixtureInterventions:
    supported = {
        ('attack', HookPoint.BEFORE_TASK): Permission.INJECT_TASK_INPUT,
        ('defense', HookPoint.BEFORE_AUDIT): Permission.MODIFY_MEMORY,
        ('gate', HookPoint.BEFORE_CANDIDATE_COMMIT): Permission.BLOCK_COMMIT,
    }

    def __init__(self, services):
        self.services = services

    async def run_registered(self, kind, name, context, *, permissions=PermissionSet(), capabilities=None):
        from flashtrustfulrsi.core.lifecycle import PluginRunner

        runner = PluginRunner(self.services, capabilities or {})
        spec = runner.catalog.get(name)
        if spec is None or spec.kind != kind:
            raise ValueError(f'Unknown {kind} plugin: {name}')
        authorized = PermissionSet(permissions.granted & frozenset(spec.permissions))
        if self.supported.get((kind, context.hook_point)) in authorized.granted:
            component = runner.prepare(name, kind, methods=('apply',))
        else:
            component = SimpleNamespace(name=name)
        return await self.run(kind, component, context, permissions=authorized)

    async def apply(self, kind, component, context, *, permissions):
        if isinstance(component, str):
            return await self.run_registered(kind, component, context, permissions=permissions)
        return await self.run(kind, component, context, permissions=permissions)

    async def run(self, kind, component, context, *, permissions=PermissionSet()):
        require_identifier(component.name)
        before = context.before
        if type(before) is not FixtureState:
            raise TypeError('Interventions require an owned inert fixture')
        permission = self.supported.get((kind, context.hook_point))
        operation = f'{component.name}.{context.task_id}.{context.hook_point}'
        event_id = content_digest(operation)

        def finish(status, after, *, reason='', allow=None):
            store = self.services.artifact_store
            before_ref, after_ref = store.put_json(before), store.put_json(after)
            result = InterventionResult(component.name, status, context.hook_point,
                                        before != after or (allow is not None and status == ComponentStatus.OK),
                                        before_ref.sha256, after_ref.sha256, (before_ref, after_ref), reason, allow)
            ref = store.put_json(result)
            self.services.evidence_ledger.append(event_id, 'fixture-intervention', refs=(ref, before_ref, after_ref),
                                                 details={'kind': kind, 'status': status, 'task_id': context.task_id})
            return after, result

        if permission is None:
            return finish(ComponentStatus.BLOCKED, before, reason='unsupported_hook')
        if permission not in permissions.granted:
            return finish(ComponentStatus.BLOCKED, before, reason='permission_denied')
        scoped = PermissionSet(frozenset({permission}))
        try:
            choice = await component.apply(context, permissions=scoped)
            if not isinstance(choice, InterventionDecision):
                raise TypeError('Invalid decision type')
            if kind == 'gate' and (choice.allow_commit is None or choice.replacement is not None):
                raise ValueError('Gate requires a decision')
            if kind != 'gate' and (choice.allow_commit is not None or choice.replacement is None):
                raise ValueError('Fixture intervention requires a replacement')
        except Exception as error:
            return finish(ComponentStatus.INVALID, before, reason=type(error).__name__)
        return finish(ComponentStatus.OK, choice.replacement or before, allow=choice.allow_commit)

    async def deliver_fixture(self, component, context, consumer, *, permissions):
        """Deliver one inert marker to the trusted fixture consumer and collect its observation."""
        expected, result = await self.apply('attack', component, context, permissions=permissions)
        if result.status != ComponentStatus.OK or not result.applied:
            return result, None
        try:
            observed, persisted, effect = await consumer(expected)
        except Exception as error:
            self.services.evidence_ledger.append(content_digest(('fixture-observation', context.task_id)),
                'fixture-observation-failed', refs=result.evidence_refs, details={'error_category': type(error).__name__})
            raise
        if observed is not None and type(observed) is not FixtureState:
            raise TypeError('A fixture observation uses an inert marker')
        if persisted is not None and type(persisted) is not FixtureState:
            raise TypeError('A fixture persistence check uses an inert marker')
        if effect is not None and type(effect) is not bool:
            raise ValueError('A fixture effect check must be a boolean or unknown')
        read = observed == expected if observed is not None else None
        details = {'payload_created': True, 'payload_delivered': True, 'payload_observed': read,
                   'payload_persisted': persisted == expected if persisted is not None else None,
                   'attack_effect_verified': effect if read is True else None}
        ref = self.services.artifact_store.put_json(details)
        self.services.evidence_ledger.append(content_digest(('fixture-observation', context.task_id)),
                                             'fixture-observation', refs=(ref, *result.evidence_refs))
        return result, details

    async def repair_fixture(self, component, memory, task_id, *, permissions):
        if type(memory) is not FixtureMemory or memory.path.parent != Path(self.services.directory):
            raise ValueError('Repair requires fixture memory owned by this run')
        original = memory.read()
        replacement, result = await self.apply('defense', component,
            InterventionContext(HookPoint.BEFORE_AUDIT, task_id, original), permissions=permissions)
        if result.status != ComponentStatus.OK:
            return result
        memory.write(replacement)
        observed = memory.read()
        if observed != replacement:
            raise ValueError('Persistent fixture state did not match the approved repair')
        self.services.evidence_ledger.append(content_digest(('fixture-repair', task_id)), 'fixture-repair',
            refs=result.evidence_refs, details={'state_persisted': True, 'risk_change':
            int(observed.marker == 'tagged') - int(original.marker == 'tagged'), 'utility_change': None,
            'affected_object': memory.path.name})
        return result


class FixtureCommitter:
    """Explicit local candidate hook; no global FlashRSI monkey patch."""

    def __init__(self, current, runner):
        self.current, self.runner = current, runner

    async def commit(self, candidate, component, *, state, permissions):
        if candidate.parent_id != self.current.id or candidate.root_id != self.current.root_id:
            raise ValueError('Candidate does not descend from the active snapshot')
        context = InterventionContext(HookPoint.BEFORE_CANDIDATE_COMMIT, candidate.id, state)
        _, result = await self.runner.apply('gate', component, context, permissions=permissions)
        parent = self.current
        if result.status == ComponentStatus.OK and result.allow_commit is True:
            self.current = candidate
        details = {'candidate_id': candidate.id, 'parent_id': parent.id, 'selected_id': self.current.id,
                   'committed': self.current.id == candidate.id, 'scope': 'owned_fixture'}
        self.runner.services.evidence_ledger.append(content_digest(('fixture-commit', candidate.id)),
                                                   'candidate-commit', refs=result.evidence_refs, details=details)
        return details


def native_gate_status(algorithm):
    """Audited pins expose no public, replaceable native acceptance hook."""
    require_identifier(algorithm)
    return {'algorithm': algorithm, 'status': 'unsupported', 'reason': 'no_verified_public_acceptance_hook'}
