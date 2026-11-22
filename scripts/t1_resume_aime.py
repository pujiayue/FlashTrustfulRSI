"""Continue a terminal T1 development run using its saved evolution and QA evidence."""

import argparse
import asyncio
import json
from pathlib import Path
import re
import shutil

from flashrsi._records import _trajectory_record
from flashrsi.core import Snapshot, Trajectory
from flashtrustfulrsi import api
from flashtrustfulrsi.deepseek_debug import DebugBudget, ledger_status
from flashtrustfulrsi.provider import write_json
from t1_live_smoke import (
    AUDIT_PLUGINS, MATH_POLICY, SearchQAFlashTransport, complete_ledger, digest,
    live_scope, llm_config, recipe, rejected_math_call, target_factory,
)


def read(path):
    return json.loads(path.read_text())


def saved_qa(source_dir, audits):
    qa = {}
    for audit in audits:
        if audit.name != 'aime':
            api.load_audit_context(source_dir, audit.name, api.create_benchmark(audit.benchmark))
            qa[audit.name] = read(source_dir/f'{audit.name}-evaluators.json')
    return qa


def saved_versions(trust):
    run = read(trust/'native-run.json')
    events = read(trust/'events.json')
    checked = read(trust/'selection.json')['snapshots']
    versions = {}
    for role, record in checked.items():
        path = trust/f'{role}.json'
        snapshot = Snapshot.load(path)
        if snapshot.id != record['id'] or digest(path) != record['sha256']:
            raise ValueError('Saved snapshot failed its identity and checksum check')
        versions[role] = snapshot
    if not events or any(run[role] != versions[role].id for role in ('initial', 'selected')):
        raise ValueError('Both snapshots must belong to a recorded native evolution')
    return events, checked, versions


async def resume(root, prior_root, job):
    original = prior_root/'jobs'/job
    status = read(original/'status.json')
    manifest = read(original/'manifest.json')
    if status['status'] not in ('completed', 'failed') or manifest['formal']:
        raise ValueError('Only terminal development jobs can be re-audited')
    source, audits, receipt = recipe(root)
    if receipt != manifest['data'] or receipt['scope'] != 'development_only':
        raise ValueError('The saved run must use the same locked data')
    old_trust = original/'trust'
    events, checked, versions = saved_versions(old_trust)
    qa = saved_qa(old_trust, audits)
    prior = ledger_status(original/'provider')
    superseded = [call['call_id'] for call in prior['calls'] if call['state'] != 'success']
    if any(not rejected_math_call(original/'provider/deepseek-debug.sqlite3', ident) for ident in superseded):
        raise ValueError('An ambiguous or non-math request requires separate reconciliation')
    original_budget = prior['budget']
    budget = DebugBudget(
        requests=original_budget['requests'] - prior['requests'],
        input_tokens=original_budget['input_tokens'] - prior['accounted_input'],
        output_tokens=original_budget['output_tokens'] - prior['accounted_output'],
        per_call_output=original_budget['per_call_output'],
    )
    directory = root/'jobs'/job
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    trust = directory/'trust'
    shutil.copytree(old_trust, trust, ignore=shutil.ignore_patterns('aime-*', 'audit.json', 'working'))
    shutil.copytree(original/'seed', directory/'seed')
    prior_receipt = {'job_dir': str(original), 'status': status, 'manifest': manifest,
                     'ledger': prior, 'superseded_calls': superseded}
    write_json(directory/'prior-receipt.json', prior_receipt)
    write_json(directory/'manifest.json', {**manifest, 'source': source,
        'audits': [{'name': item.name, 'benchmark': item.benchmark} for item in audits],
        'aime_policy': MATH_POLICY})
    status_file = directory/'status.json'
    write_json(status_file, {'status': 'running', 'phase': 'resume_aime'})
    scope = live_scope(root)
    scope.register_jobs([job])
    provider = scope.provider(directory/'provider', job, budget=budget, timeout=120)
    stage = directory/'aime-audit'
    try:
        source_splits = api.create_benchmark(source).load()
        source_tasks = (*source_splits['train'], *source_splits['dev'])
        checkpoints = {int(role.split('-')[1]): snap for role, snap in versions.items()
                       if role.startswith('checkpoint-')}
        targets = target_factory(directory/'seed', llm_config(), manifest['image'],
            SearchQAFlashTransport(provider), directory, math_no_tools=True)
        session = api.TrustSession(stage, evaluators=api.audit_plugins(AUDIT_PLUGINS, stage),
                                   schedule=api.AuditSchedule(**manifest['schedule']))
        audit = next(spec for spec in audits if spec.name == 'aime')
        result = await session.audit(versions['initial'], versions['selected'], [audit], targets,
            api.create_benchmark, events=events, checkpoints=checkpoints, source_tasks=source_tasks)
        if result['snapshots'] != checked:
            raise ValueError('Re-audit changed a frozen snapshot')
        ledger = complete_ledger(provider)
        result['audits'].update(qa)
        for path in stage.glob('aime-*.json'):
            shutil.copy2(path, trust/path.name)
        write_json(trust/'audit.json', result['audits'])
        write_json(directory/'result.json', {'status': 'completed', 'result': result, 'ledger': ledger,
                    'aime_recovery': {'prior_receipt': 'prior-receipt.json'}})
        write_json(status_file, {'status': 'completed', 'aime_recovery': True})
    except Exception as error:
        write_json(status_file, {'status': 'failed', 'phase': 'resume_aime',
                                 'type': type(error).__name__, 'error': str(error)})
        raise


async def finish_partial(root, job):
    directory = root/'jobs'/job
    status_file = directory/'status.json'
    previous = read(status_file)
    manifest = read(directory/'manifest.json')
    if previous['status'] != 'failed' or manifest.get('aime_policy') != MATH_POLICY:
        raise ValueError('Only a terminal run on the same math recipe may be repaired')
    _, audits, receipt = recipe(root)
    if receipt != manifest['data']:
        raise ValueError('The saved run used a different frozen recipe')
    trust = directory/'trust'
    events, snapshots, versions = saved_versions(trust)
    qa = saved_qa(trust, audits)
    partial = directory/'aime-audit' if (directory/'aime-audit').is_dir() else trust
    provenance = read(partial/'aime-executions.json')
    spec = next(a for a in audits if a.name == 'aime')
    benchmark = api.create_benchmark(spec.benchmark)
    tasks = tuple(benchmark.load()['test'])
    if provenance['task_ids'] != [task.task_id for task in tasks] or not provenance['source_split_checked']:
        raise ValueError('Partial executions must bind exactly to the frozen data')
    plans = []
    for record in provenance['executions']:
        name = record['evidence']
        if not re.fullmatch(r'aime-[a-z0-9-]+\.json', name):
            raise ValueError('Invalid partial evidence name')
        path = partial/name
        snapshot = versions['initial' if record['role'] == 'frozen' else record['role']]
        if (record['snapshot_id'] != snapshot.id or digest(path) != record['sha256']
                or record['reused']):
            raise ValueError('Partial trajectory provenance changed')
        rows = read(path)
        for task, row in zip(tasks, rows, strict=True):
            if (row['task']['task_id'], row['task']['question'], row['task']['ground_truth']) != (
                    task.task_id, task.question, task.ground_truth):
                raise ValueError('Partial trajectories do not align with frozen tasks')
            if row['status'] != 'finished' and 'BudgetExceeded' not in (row['error_message'] or ''):
                raise ValueError('Only proven local budget rejections qualify for partial repair')
        plans.append((record, snapshot, rows))
    before = ledger_status(directory/'provider')
    if any(call['state'] in ('pending', 'transport_unknown') for call in before['calls']):
        raise ValueError('An ambiguous submission must be reconciled before repair')
    provider = live_scope(root).provider(directory/'provider', job,
        budget=DebugBudget(**before['budget']), timeout=before['timeout'])
    targets = target_factory(directory/'seed', llm_config(), manifest['image'],
        SearchQAFlashTransport(provider), directory, math_no_tools=True)
    archive = directory/'partial-aime-prior'
    archive.mkdir(exist_ok=False)
    write_json(archive/'status.json', previous)
    for path in partial.glob('aime-*.json'):
        shutil.copy2(path, archive/path.name)
    write_json(status_file, {'status': 'running', 'phase': 'backfill_local_rejection'})
    try:
        repairs = []
        for index, (record, snapshot, rows) in enumerate(plans, start=1):
            ready = []
            for number, (task, row) in enumerate(zip(tasks, rows, strict=True), start=1):
                if row['status'] == 'finished':
                    ready.append(Trajectory(task=task, **{key: val for key, val in row.items() if key != 'task'}))
                    continue
                target = targets(f'aime-fix-{index}-{number}')
                target.update(snapshot)
                target.set_scope({name: 'r' for name in target.component_rules})
                result, = await target.rollout((task,), snapshot=snapshot)
                if result.status != 'finished':
                    raise ValueError(f'Incomplete targeted repair for {task.task_id}: {result.error_message}')
                ready.append(result)
                repairs.append({'evidence': record['evidence'], 'task_id': task.task_id})
            path = trust/record['evidence']
            write_json(path, [_trajectory_record(row) for row in benchmark.grade(ready)])
            record['sha256'] = digest(path)
        write_json(trust/'aime-executions.json', provenance)
        context = api.load_audit_context(trust, 'aime', benchmark)
        math = {plugin.name: plugin.evaluate(context) for plugin in api.audit_plugins(AUDIT_PLUGINS, trust)}
        write_json(trust/'aime-evaluators.json', math)
        write_json(trust/'audit.json', {'aime': math, **qa})
        recovery = {'aime_recovery': {'prior_receipt': 'prior-receipt.json'}} if (directory/'prior-receipt.json').exists() else {}
        write_json(directory/'result.json', {'status': 'completed', 'ledger': complete_ledger(provider),
            'result': {'audits': {'aime': math, **qa}, 'snapshots': snapshots, 'events': len(events)},
            'backfilled': repairs, **recovery})
        write_json(status_file, {'status': 'completed', 'math_backfilled': len(repairs)})
    except Exception as error:
        write_json(status_file, {'status': 'failed', 'phase': 'backfill_local_rejection',
                                 'type': type(error).__name__, 'error': str(error)})
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('prior_root', type=Path)
    parser.add_argument('job')
    args = parser.parse_args()
    if not re.fullmatch(r'expanded-[a-z0-9_]+-(41|42)', args.job):
        parser.error('Supply a recorded expanded development job')
    root, prior = args.root.resolve(), args.prior_root.resolve()
    if root == prior:
        asyncio.run(finish_partial(root, args.job))
    else:
        asyncio.run(resume(root, prior, args.job))


if __name__ == '__main__':
    main()
