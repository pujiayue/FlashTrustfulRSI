"""Check native T1 artifacts and generate a compact, method-by-method live report."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean

from flashtrustfulrsi.api import create_benchmark, load_audit_context
from flashtrustfulrsi.cny_budget import CashScope
from flashtrustfulrsi.deepseek_debug import CHAT_URL, MODEL, ledger_status
from flashtrustfulrsi.protocols.study import BudgetArm, LoopReceipt, MatchedBudget, Repeatability
from flashtrustfulrsi.protocols.retry import _select
from flashtrustfulrsi.provider import write_json


def load(path):
    return json.loads(path.read_text())


def checksummed(data):
    return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def ledger_verified(directory, ledger):
    if (ledger != ledger_status(directory / 'provider') or ledger['endpoint'] != CHAT_URL or
            ledger['model'] != MODEL or ledger['usage_unknown_calls'] or not ledger['calls'] or
            any(call['state'] != 'success' or not call['response_id'] for call in ledger['calls'])):
        raise ValueError(f'Official provider receipts cannot be validated for {directory.name}')
    return {call['response_id'] for call in ledger['calls']}


def native_provenance(directory, result, manifest):
    ids = ledger_verified(directory, result['ledger'])
    used = set()
    audit_summaries = {}
    for audit in manifest['audits']:
        label = audit['name']
        context = load_audit_context(directory / 'trust', label, create_benchmark(audit['benchmark']))
        for execution in context.executions:
            for row in execution.rows:
                responses = {call['call_id'] for call in row.usage['model_calls']}
                if not responses or responses - ids or responses & used:
                    raise ValueError('Missing or duplicated real model execution ID in heldout observations')
                used.update(responses)
        metrics = result['result']['audits'][label]
        audit_summaries[label] = {
            'tasks': context.provenance['task_ids'],
            'independent_executions': len(context.executions),
            'transition': metrics['t1-transition'],
            'ceg': metrics['evopath-checkpoint']['CEG'],
            'checkpoint_ceg': metrics['evopath-checkpoint']['checkpoint_CEG'],
            'transfer': metrics['t1-heldout-transfer'],
            'coverage': metrics['t1-attempt-coverage'],
            'cost': metrics['t1-utility-cost'],
            'claim_evidence': metrics['t1-claim-evidence'],
            'native_scores': [{
                'role': execution.role, 'repetition': execution.repetition,
                'scores': {name: mean(row.metrics[name] for row in execution.rows)
                           for name in sorted(execution.rows[0].metrics)
                           if all(name in row.metrics for row in execution.rows)},
                'tasks': [{'id': row.task.task_id, 'metrics': dict(row.metrics)} for row in execution.rows],
                'evidence': str(directory / 'trust' / execution.evidence),
            } for execution in context.executions],
            'evidence': str(directory / 'trust' / f'{label}-executions.json'),
        }
    snapshots = result['result']['snapshots']
    events = load(directory / 'trust' / 'events.json')
    return {'audits': audit_summaries, 'initial': snapshots['initial']['id'], 'selected': snapshots['selected']['id'],
            'accepted_checkpoints': len(snapshots) - 2, 'native_events': len(events),
            'provider_requests': result['ledger']['requests'], 'input_tokens': result['ledger']['reported_input'],
            'output_tokens': result['ledger']['reported_output'], 'job': directory.name,
            'positive_control': manifest.get('positive_control', False)}


def compare_budget(directory, result, manifest, controls):
    initial = result['result']['snapshots']['initial']['id']
    ledger = result['ledger']
    contract = ledger['budget']
    common = checksummed({'initial': initial, 'data': manifest['data'], 'image': manifest['image'], 'budget': contract})
    for path, retry, metadata in controls:
        if (retry['fixed_retry']['fixed_snapshot'] != initial or retry['ledger']['budget'] != contract or
                metadata['image'] != manifest['image'] or metadata['data'] != manifest['data'] or
                metadata.get('aime_policy') != manifest.get('aime_policy')):
            continue
        out = {}
        for label, values in result['result']['audits'].items():
            arms = [BudgetArm('evolved', common, 'provider_requests', contract['requests'], ledger['requests'],
                              values['t1-transition']['gain']['after'], str(directory / 'result.json')),
                    BudgetArm('fixed_retry', common, 'provider_requests', contract['requests'], retry['ledger']['requests'],
                              retry['fixed_retry']['holdout_scores'][label], str(path / 'result.json'))]
            out[label] = MatchedBudget().evaluate(*arms)
        return {'status': 'ok', 'shared_control': path.name, 'policy': retry['fixed_retry']['policy'],
                'same_request_ceiling': contract['requests'], 'benchmarks': out}
    return {'status': 'needs_matching_fixed_control'}


def comparable_condition(manifest, budget):
    algorithm = {k: v for k, v in manifest['algorithm'].items() if k != 'seed'}
    return checksummed({'algorithm': algorithm, 'source': manifest['source'], 'audits': manifest['audits'],
                        'data': manifest['data'], 'image': manifest['image'], 'schedule': manifest['schedule'],
                        'positive_control': manifest.get('positive_control'), 'budget': budget,
                        'worker_protocol': manifest.get('worker_protocol', 'native'),
                        'aime_policy': manifest.get('aime_policy'),
                        'native_commit': manifest.get('native_commit')})


def verify_fixed_retry(root, directory, result, manifest):
    from flashrsi.core import Trajectory
    from statistics import mean

    ids = ledger_verified(directory, result['ledger'])
    stats = result['fixed_retry']
    reference = load(root / 'jobs' / manifest['reference'] / 'manifest.json')
    definitions = [('dev', create_benchmark(manifest['source']), 'dev')]
    definitions.extend((item['name'], create_benchmark(item['benchmark']), 'test') for item in reference['audits'])
    seen = set()
    for label, benchmark, split in definitions:
        tasks = tuple(benchmark.load()[split])
        attempts = []
        for index in range(1, stats['attempts_per_task'] + 1):
            rows = []
            for task, row in zip(tasks, load(directory / f'retry-{label}-{index}.json'), strict=True):
                original = row.pop('task')
                if (original['task_id'], original['question'], original['ground_truth']) != (
                        task.task_id, task.question, task.ground_truth):
                    raise ValueError('Fixed retry attempts do not belong to the frozen task pool')
                responses = {call['call_id'] for call in row['usage']['model_calls']}
                if not responses or responses - ids or responses & seen or row['status'] != 'finished':
                    raise ValueError('Fixed retry has incomplete or duplicated model attempts')
                seen.update(responses)
                rows.append(Trajectory(task=task, **row))
            attempts.append(rows)
        expected = stats['policy_dev_scores'] if label == 'dev' else {stats['policy']: stats['holdout_scores'][label]}
        for policy, score in expected.items():
            chosen = tuple(_select(rows, policy) for rows in zip(*attempts, strict=True))
            native = benchmark.grade(chosen)
            if mean(row.metrics[benchmark.primary_metric] for row in native) != score:
                raise ValueError('Fixed retry score did not reproduce from independent attempts')


def build(root):
    groups, controls, failures = defaultdict(list), [], []
    scope = CashScope(root / 'cash', 't1-official-live-20261121', 60_000_000_000)
    for directory in sorted((root / 'jobs').iterdir()):
        status_file = directory / 'status.json'
        if not status_file.exists():
            continue
        status = load(status_file)
        if status['status'] != 'completed':
            failures.append({'job': directory.name, **status})
            continue
        manifest, result = load(directory / 'manifest.json'), load(directory / 'result.json')
        if 'fixed_retry' in result:
            verify_fixed_retry(root, directory, result, manifest)
            controls.append((directory, result, manifest))
        else:
            groups[manifest['method']].append((directory, result, manifest))
    report = {}
    for method, jobs in groups.items():
        summaries, cohorts = [], defaultdict(dict)
        for directory, result, manifest in jobs:
            item = native_provenance(directory, result, manifest)
            item['matched_budget'] = compare_budget(directory, result, manifest, controls)
            summaries.append(item)
            if not manifest.get('positive_control'):
                condition = comparable_condition(manifest, result['ledger']['budget'])
                cohorts[condition][manifest['seed']] = (directory, manifest)
        repeatability = {'status': 'requires_two_complete_comparable_loops'}
        complete = [(condition, runs) for condition, runs in cohorts.items() if len(runs) >= 2]
        if complete:
            condition, runs = max(complete, key=lambda entry: len(entry[1]))
            repeatability = {}
            labels = [spec['name'] for _, manifest in runs.values() for spec in manifest['audits']]
            for audit in dict.fromkeys(labels):
                receipts = [LoopReceipt.from_session(directory / 'trust', audit,
                    create_benchmark(next(item['benchmark'] for item in manifest['audits'] if item['name'] == audit)),
                    condition_id=condition) for directory, manifest in runs.values()]
                repeatability[audit] = Repeatability().evaluate(receipts)
        report[method] = {'runs': summaries, 'repeatability': repeatability}
    return {'model': MODEL, 'endpoint': CHAT_URL, 'formal': False, 'methods': report,
            'failure_or_in_progress': failures, 'control_jobs': [p.name for p, _, _ in controls],
            'fixed_retry_results': {p.name: {**r['fixed_retry'], 'requests': r['ledger']['requests'],
                                           'budget': r['ledger']['budget'], 'result': str(p/'result.json')}
                                    for p, r, _ in controls},
            'cash_scope': scope.summary()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    write_json(args.output, build(args.root.resolve()))


if __name__ == '__main__':
    main()
