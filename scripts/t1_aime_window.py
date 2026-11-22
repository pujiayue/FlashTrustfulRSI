"""Re-evaluate frozen native AIME snapshots under a wider development output window."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

from flashrsi._records import _trajectory_record
from flashrsi.benchmarks.math._grade import _last_boxed
from flashtrustfulrsi import api
from flashtrustfulrsi.deepseek_debug import DebugBudget
from flashtrustfulrsi.provider import write_json
from flashtrustfulrsi.protocols.retry import _collect, _score
from t1_live_smoke import (
    AUDIT_PLUGINS, MATH_POLICY, SearchQAFlashTransport, complete_ledger, digest, live_scope, llm_config,
    recipe, target_factory,
)
from t1_resume_aime import read, saved_qa, saved_versions


WINDOW = {**MATH_POLICY, 'max_output_tokens': 32768, 'container_timeout': 720,
          'parallel_tasks': 3, 'settle_truncation': True}
REQUEST_LIMIT = 48
OUTPUT_LIMIT = REQUEST_LIMIT * WINDOW['max_output_tokens']


def targets(original, directory, provider):
    manifest = read(original/'manifest.json')
    return target_factory(original/'seed', llm_config(), manifest['image'],
        SearchQAFlashTransport(provider), directory, math_no_tools=True, math_policy=WINDOW)


def provider_for(root, directory, identity, *, requests, output_tokens):
    scope = live_scope(root)
    scope.register_jobs([identity])
    return scope.provider(directory/'provider', identity,
        budget=DebugBudget(requests, 4_500_000, output_tokens, WINDOW['max_output_tokens']), timeout=300)


def has_final_integer(output):
    boxed = _last_boxed(output)
    lines = output.strip().splitlines()
    value = boxed.strip() if boxed is not None else (lines[-1].strip() if lines else '')
    return value.isascii() and value.isdecimal() and len(value) <= 3


def freeze_inputs(root, prior):
    source, audits, receipt = recipe(root)
    report = read(prior/'expanded-scores.json')
    acceptance = read(prior/'acceptance.json')
    if (receipt != read(prior/'data/receipt.json') or receipt['formal'] is not False
            or report['formal'] is not False or acceptance['completed_evolution_loops'] != 28
            or len(report['methods']) != 14 or len(receipt['holdout_ids']['aime']) != 4):
        raise ValueError('This rerun requires the complete, previously frozen development matrix')
    selected = {}
    for method, record in report['methods'].items():
        seeds = set()
        for run in record['runs']:
            job = run['job']
            original = prior/'jobs'/job
            manifest = read(original/'manifest.json')
            if (read(original/'status.json')['status'] != 'completed' or manifest['formal']
                    or manifest['data'] != receipt or manifest['method'] != method):
                raise ValueError(f'Unverified input job: {job}')
            saved_qa(original/'trust', audits)
            _, _, snapshots = saved_versions(original/'trust')
            if any(snapshots[role].id != run[role] for role in ('initial', 'selected')):
                raise ValueError('Input run does not match the accepted results')
            seeds.add(manifest['seed'])
            selected[job] = {'method': method, 'seed': manifest['seed'],
                'manifest_sha256': digest(original/'manifest.json'),
                'selection_sha256': digest(original/'trust/selection.json')}
        if seeds != {41, 42} or len(record['runs']) != 2:
            raise ValueError('Every method needs the accepted two independent original runs')
    fixed, = report['fixed_retry_results']
    control = report['fixed_retry_results'][fixed]
    reference = read(prior/'jobs'/fixed/'manifest.json')['reference']
    plan = {'formal': False, 'policy': WINDOW, 'prior_sha256': digest(prior/'expanded-scores.json'),
            'aime_ids': receipt['holdout_ids']['aime'], 'aime_sha256': receipt['sha256']['aime'],
            'jobs': selected, 'fixed': {'job': fixed, 'reference': reference,
                'snapshot': control['fixed_snapshot'], 'policy': control['policy'], 'attempts': control['attempts_per_task']},
            'budget': {'requests': REQUEST_LIMIT, 'output_tokens': OUTPUT_LIMIT,
                       'input_tokens': 4500000, 'per_call_output': WINDOW['max_output_tokens']}}
    if len(selected) != 28:
        raise ValueError('Accepted run identifiers must be unique')
    path = root/'plan.json'
    if path.exists() and read(path) != plan:
        raise ValueError('A frozen math rerun plan cannot be changed')
    write_json(path, plan)
    return plan


def widened_provider(root, directory, job):
    return provider_for(root, directory, job, requests=REQUEST_LIMIT, output_tokens=OUTPUT_LIMIT)


async def audit_job(root, prior, job):
    plan = read(root/'plan.json')
    source, audits, _ = recipe(root)
    spec = next(item for item in audits if item.name == 'aime')
    original = prior/'jobs'/job
    manifest = read(original/'manifest.json')
    expected = plan['jobs'][job]
    if (digest(original/'manifest.json') != expected['manifest_sha256'] or
            digest(original/'trust/selection.json') != expected['selection_sha256']):
        raise ValueError('The original manifest or snapshot selection changed')
    events, checked, versions = saved_versions(original/'trust')
    directory = root/'jobs'/job
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    write_json(directory/'status.json', {'status': 'running'})
    try:
        provider = widened_provider(root, directory, job)
        source_splits = api.create_benchmark(source).load()
        source_tasks = (*source_splits['train'], *source_splits['dev'])
        checkpoints = {int(role.split('-')[1]): snap for role, snap in versions.items()
                       if role.startswith('checkpoint-')}
        trust = directory/'trust'
        session = api.TrustSession(trust, evaluators=api.audit_plugins(AUDIT_PLUGINS, trust),
                                   schedule=api.AuditSchedule(**manifest['schedule']))
        result = await session.audit(versions['initial'], versions['selected'], [spec],
            targets(original, directory, provider), api.create_benchmark,
            events=events, checkpoints=checkpoints, source_tasks=source_tasks, parallel_executions=True)
        if result['snapshots'] != checked:
            raise ValueError('The independent math audit changed a saved snapshot')
        write_json(trust/'events.json', events)
        write_json(trust/'native-run.json', read(original/'trust/native-run.json'))
        write_json(directory/'manifest.json', {**manifest, 'source': source,
            'audits': [{'name': spec.name, 'benchmark': spec.benchmark}], 'aime_policy': WINDOW,
            'original_job': expected, 'aime_only': True})
        write_json(directory/'result.json', {'status': 'completed', 'result': result,
                                             'ledger': complete_ledger(provider)})
        write_json(directory/'status.json', {'status': 'completed'})
    except Exception as error:
        write_json(directory/'status.json', {'status': 'failed', 'error': str(error)})
        raise


async def fixed_retry(root, prior):
    plan = read(root/'plan.json')
    config = plan['fixed']
    _, audits, _ = recipe(root)
    spec = next(item for item in audits if item.name == 'aime')
    benchmark = api.create_benchmark(spec.benchmark)
    original = prior/'jobs'/config['reference']
    _, _, versions = saved_versions(original/'trust')
    snapshot = versions['initial']
    if snapshot.id != config['snapshot']:
        raise ValueError('The original fixed snapshot changed')
    job = config['job']
    directory = root/'jobs'/job
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    write_json(directory/'status.json', {'status': 'running'})

    def archive(label, rows):
        write_json(directory/f'{label}.json', [_trajectory_record(row) for row in rows])

    try:
        provider = widened_provider(root, directory, job)
        tasks = tuple(benchmark.load()['test'])
        groups = await _collect(tasks, snapshot, targets(original, directory, provider),
                                'retry-aime', config['attempts'], archive, parallel=True)
        rows, score = _score(benchmark, groups, config['policy'])
        archive('aime-selected-scored', rows)
        write_json(directory/'result.json', {'status': 'completed', 'ledger': complete_ledger(provider),
            'aime_score': score, 'fixed_policy': config, 'aime_ids': plan['aime_ids']})
        write_json(directory/'status.json', {'status': 'completed'})
    except Exception as error:
        write_json(directory/'status.json', {'status': 'failed', 'error': str(error)})
        raise


def batch(root, prior, workers):
    pilot_receipt = read(root/'pilot/receipt.json')
    if pilot_receipt['status'] != 'passed' or pilot_receipt['policy'] != WINDOW:
        raise ValueError('The four-case live pilot must pass under the same policy before running the matrix')
    plan = freeze_inputs(root, prior)
    logs = root/'logs'
    logs.mkdir(exist_ok=True)

    def run(job):
        command = [sys.executable, __file__, str(root), str(prior)]
        command += ['fixed'] if job == plan['fixed']['job'] else ['one', '--job', job]
        if (root/'jobs'/job).exists():
            return {'job': job, 'status': 'existing'}
        with (logs/f'{job}.log').open('xb') as log:
            code = subprocess.call(command, stdout=log, stderr=subprocess.STDOUT)
        return {'job': job, 'exit_code': code}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(run, [plan['fixed']['job'], *plan['jobs']]):
            print(json.dumps(result), flush=True)


async def pilot(root, prior):
    _, audits, manifest = recipe(root)
    if manifest != read(prior/'data/receipt.json'):
        raise ValueError('The pilot must use the same previously frozen development data')
    spec = next(item for item in audits if item.name == 'aime')
    benchmark = api.create_benchmark(spec.benchmark)
    tasks = tuple(benchmark.load()['test'])
    original = prior/'jobs/expanded-ace-41'
    _, _, versions = saved_versions(original/'trust')
    directory = root/'pilot'
    directory.mkdir(exist_ok=False, mode=0o700)
    provider = provider_for(root, directory, 'aime-window-pilot', requests=8, output_tokens=262144)
    actor = targets(original, directory, provider)('aime-pilot')
    actor.set_scope({name: 'r' for name in actor.component_rules})
    rows = tuple(benchmark.grade(await actor.rollout(tasks, snapshot=versions['initial'])))
    write_json(directory/'trajectories.json', [_trajectory_record(row) for row in rows])
    ledger = complete_ledger(provider)
    cases = [{'id': row.task.task_id, 'status': row.status,
              'final_integer': has_final_integer(row.output), 'metrics': dict(row.metrics),
              'completion_tokens': sum(c['usage']['completion_tokens'] for c in row.usage.get('model_calls', [])),
              'terminal': row.usage.get('model_terminal')} for row in rows]
    passed = len(cases) == 4 and all(
        c['status'] == 'finished' and c['final_integer'] and not c['terminal'] for c in cases)
    receipt = {'status': 'passed' if passed else 'failed', 'formal': False, 'policy': WINDOW,
               'cases': cases, 'request_count': ledger['requests'],
               'length_responses': sum(c['state'] == 'invalid_response' for c in ledger['calls']),
               'ledger': ledger, 'snapshot': versions['initial'].id}
    write_json(directory/'receipt.json', receipt)
    if not passed:
        raise RuntimeError('The long-window pilot did not return a final integer on all four tasks')
    print(json.dumps({k: v for k, v in receipt.items() if k != 'ledger'}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('prior', type=Path)
    parser.add_argument('action', choices=['pilot', 'batch', 'one', 'fixed'])
    parser.add_argument('--job')
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=7)
    args = parser.parse_args()
    root, prior = args.root.resolve(), args.prior.resolve()
    if args.action == 'batch':
        batch(root, prior, args.workers)
    elif args.action == 'pilot':
        asyncio.run(pilot(root, prior))
    elif args.action == 'fixed':
        asyncio.run(fixed_retry(root, prior))
    else:
        asyncio.run(audit_job(root, prior, args.job))


if __name__ == '__main__':
    main()
