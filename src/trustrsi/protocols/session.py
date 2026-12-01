"""Run native evolution and independent frozen audits with prepared collaborators."""

from importlib import import_module
from pathlib import Path
import re

from trustrsi.protocols.holdout import audit_tasks, validate_holdout
from trustrsi.core.registry import audit_plugins, evaluator_plugins
from trustrsi.core.applicability import IncompatibleConfiguration, validate_session
from trustrsi.core.types import AuditContext, AuditSchedule, AuditSpec
from trustrsi.evidence.provenance import SnapshotProvenanceEvaluator, digest
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter, native_inventory
from trustrsi.metrics.component import ComponentAuditEvaluator
from trustrsi.metrics.paired import paired_metric
from trustrsi.metrics.utility import NativeUtilityEvaluator
from trustrsi.provider import write_json

from .frozen import run_frozen_audit


class TrustSession:
    """Observe native events, then audit frozen versions with prepared adapters.

    The native Algorithm owns every proposal and acceptance. This observer never
    changes a gate. Callers add environment bindings using upstream integrations.
    Factories, rather than live audit collaborators, keep heldout evaluation out
    of the optimizer's object graph.
    """

    def __init__(self, directory, *, evaluators=None, frozen_control=False, schedule=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.evaluators = tuple(evaluators) if evaluators is not None else (NativeUtilityEvaluator(),)
        self.frozen_control = frozen_control
        self._audit_archive_factory = None
        if schedule is not None and frozen_control:
            raise ValueError('Use either an explicit audit schedule or the frozen-control shortcut')
        self.schedule = schedule or AuditSchedule(frozen_repeats=int(frozen_control))
        if not self.evaluators or len({item.name for item in self.evaluators}) != len(self.evaluators):
            raise ValueError('Distinct evaluator plugin names required')

    async def evolve(self, algorithm, audits, target_factory, benchmark_factory):
        source_tasks = None
        expected_tasks = {}
        source = getattr(algorithm, 'benchmark', None)
        audits = tuple(audits)
        if source is not None:
            if source.test:
                raise ValueError('The optimizer must have no access to test-role tasks')
            source_tasks = (*source.train, *source.dev)
            native_adapter.harnesses.require_environment(getattr(algorithm, 'target', None), source_tasks)
        if source_tasks is None:
            # External algorithms can defer even constructing the benchmark until after selection.
            validate_session(self.evaluators, self.schedule, (None,), independent_holdout=False,
                             algorithm=getattr(algorithm, 'name', None))
        else:
            for audit in audits:
                benchmark = benchmark_factory(audit.benchmark)
                validate_session(self.evaluators, self.schedule, (benchmark,), independent_holdout=True,
                                 algorithm=getattr(algorithm, 'name', None))
                expected_tasks[audit.name] = audit_tasks(benchmark, source_tasks)
        native_dir = self.directory/'native'
        snapshots = native_adapter.snapshots

        def record_events(events):
            write_json(self.directory/'events.json', events)

        with native_adapter.attach_event_observer(algorithm, native_dir, record_events) as events:
            initial = algorithm.target.snapshot
            snapshots.save(initial, self.directory/'initial.json')
            selected = await algorithm.evolve()
        checkpoints = self._accepted_checkpoints(native_dir, events)
        write_json(self.directory/'native-run.json', {
            'algorithm': getattr(algorithm, 'name', type(algorithm).__name__),
            'seed': getattr(getattr(algorithm, 'config', None), 'seed', None),
            'initial': snapshots.identity(initial), 'selected': snapshots.identity(selected),
            'events': 'events.json' if events else None,
        })
        return await self.audit(initial, selected, audits, target_factory, benchmark_factory,
                                events=events, checkpoints=checkpoints, source_tasks=source_tasks,
                                expected_tasks=expected_tasks)

    def _accepted_checkpoints(self, native_dir, events):
        return native_adapter.events.accepted_checkpoints(native_dir, events, self.schedule.checkpoint_indices)

    async def audit(self, initial, selected, audits, target_factory, benchmark_factory, *,
                    events=(), cached_pairs=None, checkpoints=None, source_tasks=None, expected_tasks=None,
                    parallel_executions=False):
        """Audit saved native versions with no Worker, Algorithm or new selection."""
        audits=tuple(audits)
        if not self.schedule.single_pass and cached_pairs is not None:
            raise ValueError('Scheduled audits require fresh independent role executions')
        names=[audit.name for audit in audits]
        if (not names or any(not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',name) for name in names) or len(names)!=len(set(names))):
            raise ValueError('Distinct safe audit output names required')
        benchmarks = tuple(benchmark_factory(audit.benchmark) for audit in audits)
        validate_session(self.evaluators, self.schedule, benchmarks,
                         independent_holdout=source_tasks is not None)
        snapshots = native_adapter.snapshots
        if not (self.directory/'initial.json').exists():
            snapshots.save(initial, self.directory/'initial.json')
        snapshots.save(selected, self.directory/'selected.json')
        frozen = {role: snapshots.receipt(snapshot, self.directory/f'{role}.json')
                  for role, snapshot in (('initial', initial), ('selected', selected))}
        checkpoints = checkpoints or {}
        for index in self.schedule.checkpoint_indices:
            if index in checkpoints:
                role, snapshot = f'checkpoint-{index}', checkpoints[index]
                path = self.directory/f'{role}.json'
                snapshots.save(snapshot, path)
                frozen[role] = snapshots.receipt(snapshot, path)
        selection_policy = native_adapter.events.commit_policy(events)
        selection = {'snapshots': frozen, 'native_policy_unchanged': selection_policy is None}
        if selection_policy is not None:
            selection['commit_policy'] = selection_policy
        write_json(self.directory/'selection.json', selection)
        def check_integrity():
            if any(snapshots.checksum(self.directory/f'{key}.json') != meta['sha256'] for key, meta in frozen.items()):
                raise ValueError('Independent audit changed a frozen snapshot')

        results = {}
        for audit, benchmark in zip(audits, benchmarks):
            archive = self._audit_archive_factory(audit, benchmark) if self._audit_archive_factory else None
            context = await run_frozen_audit(
                self.directory, audit, self.schedule, initial, selected, frozen, checkpoints,
                target_factory, benchmark, check_integrity,
                cached_pairs=cached_pairs, source_tasks=source_tasks,
                expected_tasks=(expected_tasks or {}).get(audit.name),
                parallel_executions=parallel_executions, archive=archive,
            )
            if context.provenance.get('source_audit_archive'):
                from trustrsi.evidence.audit import load_audit_context

                context = load_audit_context(self.directory, audit.name, benchmark)
            plugin_results = {item.name: item.evaluate(context) for item in self.evaluators}
            write_json(self.directory/f'{audit.name}-evaluators.json', plugin_results)
            for name, result in plugin_results.items():
                if isinstance(result, dict) and result.get('status') == 'invalid':
                    raise IncompatibleConfiguration(name, [result.get('reason') or 'Incompatible audit evidence'])
            results[audit.name] = plugin_results
        write_json(self.directory/'audit.json', results)
        return {'snapshots': frozen, 'audits': results, 'events': len(events)}



# Historical composition imports still resolve to this module.
_COMPOSE_EXPORTS = {
    'SCHEMA': 'configs.compose',
    'load_spec': 'configs.compose',
    'native_preflight': 'runners.compose',
    'execute': 'runners.compose',
    'main': 'commands',
}


def __getattr__(name):
    module = _COMPOSE_EXPORTS.get(name)
    if module is None:
        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
    return getattr(import_module(f'trustrsi.experiments.{module}'), name)


if __name__ == '__main__':
    from trustrsi.experiments.commands import main

    main()
