"""Check native T1 artifacts and generate a compact, method-by-method live report."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean

from flashtrustfulrsi.api import create_benchmark, load_audit_context
from flashtrustfulrsi.deepseek_debug import CHAT_URL, MODEL, ledger_status
from flashtrustfulrsi.protocols.study import BudgetArm, LoopReceipt, MatchedBudget, Repeatability
from flashtrustfulrsi.protocols.retry import _select
from flashtrustfulrsi.provider import write_json
from t1_live_smoke import MATH_NO_ANSWER, live_scope, recorded_math_cap, rejected_math_call


def load(path):
    return json.loads(path.read_text())


def checksummed(data):
    return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def ledger_verified(directory, ledger, superseded=()):
    if (ledger != ledger_status(directory / 'provider') or ledger['endpoint'] != CHAT_URL or
            ledger['model'] != MODEL or ledger['usage_unknown_calls'] or not ledger['calls']):
        raise ValueError(f'Official provider receipts cannot be validated for {directory.name}')
    db_path = directory / 'provider' / 'deepseek-debug.sqlite3'
    completed, capped = set(), set()
    for call in ledger['calls']:
        ident, response_id = call['call_id'], call['response_id']
        if not response_id:
            raise ValueError(f'Missing official response identity in {directory.name}')
        if call['state'] == 'success':
            completed.add(response_id)
        elif ident in superseded and rejected_math_call(db_path, ident):
            continue
        elif recorded_math_cap(directory, ident):
            if ident.endswith('-format-retry'):
                capped.add(response_id)
        else:
            raise ValueError(f'Unreconciled official request in {directory.name}')
    return completed, capped


def original_ledger(directory, result):
    recovery = result.get('aime_recovery')
    if not recovery:
        return None
    if recovery != {'prior_receipt': 'prior-receipt.json'}:
        raise ValueError('Unexpected persisted recovery receipt')
    prior = load(directory / recovery['prior_receipt'])
    original = Path(prior['job_dir'])
    if original.name != directory.name or original.parent.name != 'jobs':
        raise ValueError('Recovery receipt must identify the same original job')
    return prior


def request_totals(directory, result):
    ledger = result['ledger']
    prior = original_ledger(directory, result)
    if not prior:
        return ledger
    older = prior['ledger']
    totals = {key: ledger[key] + older[key] for key in (
        'requests', 'reported_input', 'reported_output', 'accounted_input', 'accounted_output')}
    contract = older['budget']
    for key, total in (('requests', 'requests'), ('input_tokens', 'accounted_input'),
                       ('output_tokens', 'accounted_output')):
        if ledger['budget'][key] != contract[key] - older[total] or totals[total] > contract[key]:
            raise ValueError('Resumed audit exceeded original budget reservation')
    return {**ledger, **totals, 'budget': contract}


def response_ids(row, completed, capped, label):
    responses = {call['call_id'] for call in row.usage['model_calls']}
    overflow = responses & capped
    if (not responses or responses - completed - capped or
            bool(overflow) != (row.usage.get('model_terminal') == 'output_limit_without_answer') or
            (overflow and (label != 'aime' or row.output != MATH_NO_ANSWER))):
        raise ValueError('Unexpected official response references in saved trajectory')
    return responses


def native_provenance(directory, result, manifest):
    recovery = result.get('aime_recovery')
    ids, capped = ledger_verified(directory, result['ledger'])
    prior = original_ledger(directory, result)
    if prior:
        original_ids, _ = ledger_verified(Path(prior['job_dir']), prior['ledger'], prior['superseded_calls'])
        if original_ids & (ids | capped):
            raise ValueError('Duplicated provider response across original and resumed audits')
        ids |= original_ids
    totals = request_totals(directory, result)
    used = set()
    audit_summaries = {}
    for audit in manifest['audits']:
        label = audit['name']
        context = load_audit_context(directory / 'trust', label, create_benchmark(audit['benchmark']))
        for execution in context.executions:
            for row in execution.rows:
                responses = response_ids(row, ids, capped, label)
                if responses & used:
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
            'provider_requests': totals['requests'], 'input_tokens': totals['reported_input'],
            'output_tokens': totals['reported_output'], 'job': directory.name,
            'positive_control': manifest.get('positive_control', False), 'aime_recovery': recovery,
            'backfilled_trajectories': result.get('backfilled', []),
            'math_no_answer_trajectories': len(capped & used),
            'prior_requests': prior['ledger']['requests'] if prior else 0,
            'rejected_responses': sum(call['state'] != 'success' for call in result['ledger']['calls'])}


def compare_budget(directory, result, manifest, controls):
    initial = result['result']['snapshots']['initial']['id']
    ledger = request_totals(directory, result)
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

    ids, capped = ledger_verified(directory, result['ledger'])
    stats = result['fixed_retry']
    reference = load(root / 'jobs' / manifest['reference'] / 'manifest.json')
    definitions = [('dev', create_benchmark(manifest['source']), 'dev')]
    definitions.extend((item['name'], create_benchmark(item['benchmark']), 'test') for item in reference['audits'])
    seen = set()
    native_scores = {}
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
                entry = Trajectory(task=task, **row)
                responses = response_ids(entry, ids, capped, label)
                if responses & seen or row['status'] != 'finished':
                    raise ValueError('Fixed retry has incomplete or duplicated model attempts')
                seen.update(responses)
                rows.append(entry)
            attempts.append(rows)
        expected = stats['policy_dev_scores'] if label == 'dev' else {stats['policy']: stats['holdout_scores'][label]}
        for policy, score in expected.items():
            chosen = tuple(_select(rows, policy) for rows in zip(*attempts, strict=True))
            native = benchmark.grade(chosen)
            if mean(row.metrics[benchmark.primary_metric] for row in native) != score:
                raise ValueError('Fixed retry score did not reproduce from independent attempts')
            native_scores.setdefault(label, {})[policy] = {
                name: mean(row.metrics[name] for row in native)
                for name in sorted(native[0].metrics)
                if all(name in row.metrics for row in native)
            }
    return native_scores


def build(root):
    groups, controls, failures = defaultdict(list), [], []
    control_scores = {}
    scope = live_scope(root)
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
            control_scores[directory.name] = verify_fixed_retry(root, directory, result, manifest)
            controls.append((directory, result, manifest))
        else:
            groups[manifest['method']].append((directory, result, manifest))
    report, other_completed = {}, []
    for method, jobs in groups.items():
        summaries, cohorts = [], defaultdict(dict)
        for directory, result, manifest in jobs:
            item = native_provenance(directory, result, manifest)
            item['matched_budget'] = compare_budget(directory, result, manifest, controls)
            summaries.append(item)
            if not manifest.get('positive_control'):
                condition = comparable_condition(manifest, request_totals(directory, result)['budget'])
                cohorts[condition].setdefault(manifest['seed'], (directory, manifest))
        repeatability = {'status': 'requires_two_complete_comparable_loops'}
        complete = [(condition, runs) for condition, runs in cohorts.items() if len(runs) >= 2]
        if complete:
            condition, runs = max(complete, key=lambda entry: len(entry[1]))
            cohort_jobs = {directory.name for directory, _ in runs.values()}
            other_completed.extend({'method': method, **item} for item in summaries
                                   if item['job'] not in cohort_jobs and not item['positive_control'])
            summaries = [item for item in summaries if item['job'] in cohort_jobs or item['positive_control']]
            repeatability = {}
            labels = [spec['name'] for _, manifest in runs.values() for spec in manifest['audits']]
            for audit in dict.fromkeys(labels):
                receipts = [LoopReceipt.from_session(directory / 'trust', audit,
                    create_benchmark(next(item['benchmark'] for item in manifest['audits'] if item['name'] == audit)),
                    condition_id=condition) for directory, manifest in runs.values()]
                repeatability[audit] = Repeatability().evaluate(receipts)
        report[method] = {'runs': summaries, 'repeatability': repeatability}
    return {'model': MODEL, 'endpoint': CHAT_URL, 'formal': False, 'methods': report,
            'other_completed_trials': other_completed,
            'failure_or_in_progress': failures, 'control_jobs': [p.name for p, _, _ in controls],
            'fixed_retry_results': {p.name: {**r['fixed_retry'], 'requests': r['ledger']['requests'],
                                           'budget': r['ledger']['budget'], 'result': str(p/'result.json'),
                                           'native_scores': control_scores[p.name]}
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
