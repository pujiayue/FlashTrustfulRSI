"""Verify and score the saved official FlashRSI runs without new model requests."""

import argparse
import json
from pathlib import Path

from trustrsi.api import audit_plugins, create_benchmark, load_audit_context
from trustrsi.deepseek_debug import CHAT_URL, MODEL, ledger_status
from trustrsi.metrics.t1.aggregation import primary_pair
from trustrsi.metrics.t1.gate_audit import ReuseAudit, TrustAudit, native_promotion_observation
from trustrsi.protocols.studies import MatchedBudget, Repeatability
from trustrsi.protocols.studies.budget import BudgetArm
from trustrsi.protocols.studies.repeatability import LoopReceipt
from trustrsi.provider import write_json

from scripts.t1_live_smoke import recipe

AUDIT = ['t1-transition', 'evopath-checkpoint', 't1-heldout-transfer', 't1-attempt-coverage',
         't1-utility-cost', 't1-claim-evidence', 't1-ordered-audit', 't1-pace-evidence',
         't1-sage-regression', 't1-sgm-confirmation-bound', 't1-reuse-false-promotions',
         't1-trust-observed-rates']


def load_json(path):
    return json.loads(path.read_text())


def verify_job(job):
    manifest = load_json(job / 'manifest.json')
    if manifest['model'] != MODEL or manifest['endpoint'] != CHAT_URL or manifest['formal'] is not False:
        raise ValueError('An official development-only run is required')
    result = load_json(job / 'result.json')
    ledger = ledger_status(job / 'provider')
    if result['status'] != 'completed' or not ledger['calls'] or ledger['usage_unknown_calls'] or any(
            call['state'] != 'success' for call in ledger['calls']):
        raise ValueError('Every official request must have a completed vendor receipt')
    if ledger != result['ledger']:
        raise ValueError('Official ledger differs from the completed job receipt')
    return result, ledger


def build(root, retry_job='pjy-fixed-budget15', reference_job='pjy-opro-41'):
    _, specs, data = recipe(root)
    retry_path = root / 'jobs' / retry_job
    report = {'model': MODEL, 'endpoint': CHAT_URL, 'formally_evaluated': False, 'data': data, 'benchmarks': {}}
    jobs = sorted(path for path in (root / 'jobs').glob('pjy-*')
                  if path.name.startswith(('pjy-ace-', 'pjy-opro-')))
    completed = {}
    for job in jobs:
        if not (job / 'result.json').is_file():
            continue
        completed[job] = verify_job(job)
    retry = verify_job(retry_path) if (retry_path / 'result.json').is_file() else None
    for spec in specs:
        benchmark = create_benchmark(spec.benchmark)
        runs, observations, methods = {}, [], {}
        for job, (_, ledger) in completed.items():
            directory = job / 'trust'
            context = load_audit_context(directory, spec.name, benchmark)
            raw = load_json(directory / 'selection.json')
            if raw['native_policy_unchanged'] is not True:
                raise ValueError('Unexpected intervention in native selection')
            run = load_json(directory / 'native-run.json')
            method = run['algorithm']
            methods.setdefault(method, []).append(LoopReceipt.from_session(
                directory, spec.name, benchmark, condition_id='pjy-native-rsi-fixed-dev-v1'))
            observation = native_promotion_observation(directory, context)
            if observation is not None:
                observations.append(observation)
            runs[job.name] = {'native': method, 'seed': run['seed'],
                'successful_official_requests': len(ledger['calls']), 'evidence': str(directory),
                'initial': run['initial'], 'selected': run['selected'],
                'native_policy_unchanged': True,
                'metrics': {metric.name: metric.evaluate(context) for metric in audit_plugins(AUDIT, directory)}}
        budget = None
        reference_path = root / 'jobs' / reference_job
        if retry and reference_path in completed:
            result, ledger = retry
            reference_ledger = completed[reference_path][1]
            if ledger['budget'] != reference_ledger['budget']:
                raise ValueError('Different run-level budget configurations')
            baseline = load_audit_context(reference_path / 'trust', spec.name, benchmark)
            cap = ledger['budget']['requests']
            first = BudgetArm('evolved', spec.name, 'official_calls', cap, len(reference_ledger['calls']),
                              primary_pair(baseline, baseline.before, baseline.after)['after'], str(reference_path))
            second = BudgetArm('fixed_retry', spec.name, 'official_calls', cap, len(ledger['calls']),
                               result['fixed_retry']['holdout_scores'][spec.name], str(retry_path))
            budget = MatchedBudget().evaluate(first, second)
            budget['actual_calls_equal'] = first.actual == second.actual
        report['benchmarks'][spec.name] = {'runs': runs,
            'repeatability': {method: Repeatability().evaluate(receipts) for method, receipts in methods.items()},
            'matched_budget': budget, 'native_promotions': sum(item.accepted for item in observations),
            'rejected_candidates_with_independent_scores': sum(not item.accepted for item in observations),
            'reuse': ReuseAudit().evaluate(observations), 'trust': TrustAudit().evaluate(observations)}
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_root', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--retry-job', default='pjy-fixed-budget15')
    parser.add_argument('--reference-job', default='pjy-opro-41')
    args = parser.parse_args()
    write_json(args.output, build(args.run_root.resolve(), args.retry_job, args.reference_job))
