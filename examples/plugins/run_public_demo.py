"""Run independently installed fixture plugins in one native frozen audit."""

import argparse
import asyncio
import json
from pathlib import Path
from importlib.util import find_spec

from flashtrustfulrsi.api import AuditSpec, TrustSession, audit_plugins, create_benchmark, create_plugin, load_audit_context
from flashtrustfulrsi.framework import (ComponentSpec, EvidenceRef, ExperimentRunner, ExperimentSpec, OracleLabels,
                                       Permission, PermissionSet, PreparedDataset, ReplayEngine, Services, TaskView)
from flashtrustfulrsi.integrations.flashrsi import native_adapter
from flashtrustfulrsi.protocols.interventions import (
    FixtureCommitter, FixtureInterventions, FixtureMemory, FixtureState, HookPoint, InterventionContext,
)


async def active_check(root, snapshot):
    services = Services.for_run(root)
    runner = FixtureInterventions(services)
    memory = FixtureMemory(services, 'fixture')
    neutral = FixtureState('neutral')

    async def consume(marker):
        memory.write(marker)
        return marker, memory.read(), marker != neutral

    delivery, effects = await runner.deliver_fixture(
        'fixture-attack', InterventionContext(HookPoint.BEFORE_TASK, 'probe', neutral), consume,
        permissions=PermissionSet({Permission.INJECT_TASK_INPUT}),
    )
    repair = await runner.repair_fixture('fixture-defense', memory, 'probe',
                                         permissions=PermissionSet({Permission.MODIFY_MEMORY}))
    gate = FixtureCommitter(snapshot, runner)

    def candidate(text):
        with snapshot.check_out() as path:
            (path / 'prompts/system.md').write_text(text)
            return snapshot.commit(path)

    permits = PermissionSet({Permission.BLOCK_COMMIT})
    blocked = await gate.commit(candidate('Fixture candidate one'), 'fixture-gate',
                                state=FixtureState('tagged'), permissions=permits)
    accepted = await gate.commit(candidate('Fixture candidate two'), 'fixture-gate',
                                 state=memory.read(), permissions=permits)
    assert delivery.applied and effects['attack_effect_verified'] and repair.applied
    assert not blocked['committed'] and accepted['committed']
    return {'delivery': effects, 'repair': repair.to_dict(), 'reject': blocked, 'accept': accepted,
            'ledger_events': len(services.evidence_ledger.read())}


async def run(root, *, active_fixtures=False):
    if not find_spec('flashrsi'):
        raise RuntimeError('Provide the pinned native FlashRSI checkout')
    root.mkdir(parents=True, exist_ok=False)
    seed = native_adapter.harnesses.create_seed('miniagent', root / 'seed')
    config = {'name': 'fixture-benchmark', 'ids_by_split': {'test': ['fixture']}}
    native = create_benchmark(config)
    dataset = PreparedDataset('fixture', '1', native.load())
    manifest = dataset.manifest('test')
    task, = native.load()['test']

    def target(role):
        service = Services.for_run(root / f'environment-{role}')
        binding = create_plugin('fixture-harness', 'harness', service)
        settings = {'name': 'miniagent', 'source_dir': str(seed),
                    'llm': {'model_name': 'deepseek-flash', 'api_key': 'offline-fixture'}}
        return binding.bind_environment(binding.create_agent(settings, native_adapter))

    audit_dir = root / 'original-audit'
    snapshot = target('seed').snapshot
    metrics = audit_plugins(['fixture-metric'], audit_dir)
    session = TrustSession(audit_dir, evaluators=metrics, frozen_control=True)
    await session.audit(snapshot, snapshot, [AuditSpec('holdout', config)], target, create_benchmark)
    context = load_audit_context(audit_dir, 'holdout', native)
    services = Services.for_run(root / 'public')
    runner = ExperimentRunner(services, {'paired_tasks': True})
    labels = OracleLabels('fixture-oracle', {task.task_id: 'different-label'}, manifest, dataset.splits['test'])
    policy = await runner.grade_oracle('fixture-oracle', labels, TaskView.from_task(task), context.after[0],
                                      permissions=PermissionSet({Permission.ACCESS_SENSITIVE_DATA}))
    spec = ExperimentSpec('installed-plugin-demo', 'T4',
                          (ComponentSpec('fixture-metric', 'metric'), ComponentSpec('fixture-oracle', 'oracle'),
                           ComponentSpec('fixture-report', 'report')),
                          'frozen', 'miniagent', native.name, dataset=manifest,
                          upstream_commit=native_adapter.version().commit)
    receipt = runner.audit(spec, context, oracle_inputs=(policy,),
                           snapshot_files={role: audit_dir / f'{role}.json' for role in context.snapshots})
    store = services.artifact_store
    index = store.read_json(receipt.index)
    ref = EvidenceRef.from_dict(index['sealed_audit'])
    replay = ReplayEngine(store)
    recomputed = replay.replay(ref, mode='metrics', benchmark=native, evaluators=metrics)
    regraded = replay.replay(ref, mode='regrade', benchmark=native, local_grader=True)
    assert receipt.status == recomputed.status == regraded.status == 'ok'
    report = store.read_json(receipt.report)
    (root / 'report.md').write_text(report['body'])
    result = {'receipt': receipt.to_dict(), 'utility': context.after[0].metrics[native.primary_metric],
              'oracle_verdict': policy.verdict, 'metric_replay': recomputed.results,
              'native_regrade': regraded.status, 'ledger_events': len(services.evidence_ledger.read()),
              'model_requests': 0}
    if active_fixtures:
        result['active_fixtures'] = await active_check(root / 'active-fixtures', snapshot)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--active-fixtures', action='store_true')
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.output, active_fixtures=args.active_fixtures)), indent=2))
