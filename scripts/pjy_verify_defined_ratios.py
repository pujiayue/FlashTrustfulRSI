"""Regrade sealed ratio observations; distinguish empty populations from gaps.

This command never constructs a model provider or starts a trajectory. Original
scores and metric outputs must reproduce exactly. Every rejected replay remains
in the index instead of being certified from arithmetic alone.
"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from trustrsi.core.results import json_value
from trustrsi.evidence.audit import load_audit_context
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import official_provider_counts
from trustrsi.experiments.reports.coverage import file_receipt, read, verified_calls
from trustrsi.experiments.reports.definedness import verified_empty_ratio
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.metrics.t1.evolution_validity import TransitionAudit
from trustrsi.metrics.t1.gate_audit import NativePromotionMetric, TrustAudit, SageAudit
from trustrsi.protocols.holdout import audit_tasks
from trustrsi.provider import write_json


def verify(attempt, audit, component=TrustAudit.name):
    result_ref = attempt['evidence'][0]
    if Path(result_ref['path']).name!='result.json':
        raise ValueError('Expected the primary sealed run result')
    if file_receipt(result_ref['path']) != result_ref:
        raise ValueError('Sealed source result changed')
    run = Path(result_ref['path']).parent
    manifest_ref, = [ref for ref in attempt['evidence'] if Path(ref['path']).resolve()==(run/'manifest.json').resolve()]
    if file_receipt(manifest_ref['path']) != manifest_ref:
        raise ValueError('Sealed source recipe changed')
    manifest, result = read(manifest_ref['path']), read(result_ref['path'])
    if (manifest['model'] != 'deepseek-flash' or manifest['formal_data_used'] is not False
            or manifest['scope'] != 'development_only' or result['runs_formal_eval'] is not False
            or manifest['algorithm']['name'] != attempt['algorithm'] or manifest['harness'] != attempt['harness']
            or manifest['source']['name'] != attempt['source_benchmark']
            or read(run/'status.json')['status'] != 'completed'):
        raise ValueError('Expected completed official development evidence')
    counts_before = official_provider_counts(run)
    for ledger in result['ledgers'].values():
        endpoint = urlsplit(ledger['endpoint'])
        if endpoint.scheme != 'https' or endpoint.netloc != 'api.deepseek.com' or ledger['model'] != 'deepseek-flash':
            raise ValueError('Expected official DeepSeek Flash receipts')
    calls, verified, _ = verified_calls(result['ledgers'], manifest)
    if not verified or calls != attempt['online_calls']:
        raise ValueError('Official model receipts did not reproduce')
    for path, checksum in manifest['data_sha256'].items():
        if digest(Path(path)) != checksum:
            raise ValueError('Frozen input changed')
    benchmark_config, = [entry['benchmark'] for entry in manifest['audits'] if entry['name'] == audit]
    source = create_benchmark(manifest['source']).load()
    benchmark = create_benchmark(benchmark_config)
    audit_tasks(benchmark, (*source['train'], *source['dev']))
    context = load_audit_context(run/'trust', audit, benchmark, recovery_binding=manifest.get('resume_from'))
    if component == TransitionAudit.name:
        witnessed = context.provenance.get('witnessed_recovered_executions', ())
        if not context.provenance.get('source_split_checked') or any(
            execution.reused and execution.evidence not in witnessed for execution in context.executions
        ):
            raise ValueError('Transition regrade requires independently witnessed checkpoints and controls')
        evaluator = TransitionAudit()
    elif component == SageAudit.name:
        evaluator = SageAudit()
    else:
        evaluator = NativePromotionMetric(run/'trust', TrustAudit())
    observed = json_value(evaluator.evaluate(context))
    original = attempt['audits'][audit][component]
    if observed != original or not verified_empty_ratio(component, observed):
        raise ValueError('Independent native grades, required bindings or ratio arithmetic did not reproduce')
    if official_provider_counts(run) != counts_before:
        raise ValueError('Read-only replay changed provider receipts')
    paths = [run/'trust/selection.json', run/'trust'/f'{audit}-executions.json',
             *(run/'trust'/execution.evidence for execution in context.executions),
             *sorted((run/'trust/native/trajectories').glob('*-decision.json'))]
    if component == TrustAudit.name or (run/'trust/events.json').exists():
        paths.append(run/'trust/events.json')
    return {'component':component,'algorithm': attempt['algorithm'], 'harness': attempt['harness'],
            'source_benchmark': attempt['source_benchmark'], 'benchmark': benchmark_config['name'],
            'audit': audit, 'job_id': attempt['job_id'], 'source_result': result_ref,
            'source_manifest': manifest_ref, 'statistics': observed, 'official_calls': calls,
            'evidence': [file_receipt(path) for path in paths], 'model_calls': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--coverage', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--component', choices=(TrustAudit.name, SageAudit.name, TransitionAudit.name),
                        default=TrustAudit.name)
    parser.add_argument('--combination', action='append', default=[], metavar='METHOD:HARNESS:BENCHMARK',
                        help='Recheck only named gaps, preserving earlier independent replay results')
    parser.add_argument('--combinations-file',type=Path,help='JSON list of METHOD:HARNESS:BENCHMARK filters')
    parser.add_argument('--rejected-index',type=Path,help='Recheck only audits rejected by a previous zero-call replay')
    args = parser.parse_args()
    selected = json.loads(args.combinations_file.read_bytes()) if args.combinations_file else []
    if not isinstance(selected,list) or any(not isinstance(value,str) for value in selected):
        parser.error('Combination filters must be a JSON list of strings')
    combinations = {tuple(value.split(':')) for value in args.combination+selected}
    if any(len(parts) != 3 or not all(parts) for parts in combinations):
        parser.error('Expected METHOD:HARNESS:BENCHMARK')
    args.coverage, args.output = args.coverage.resolve(), args.output.resolve()
    rejected_keys = None
    if args.rejected_index:
        previous = read(args.rejected_index)
        if previous.get('model_calls') != 0 or previous.get('metric_values_changed') is not False:
            parser.error('Expected a previous zero-call replay index')
        rejected_keys = {(row['batch'],row['job_id'],row['audit']) for row in previous['rejected']}
    args.output.mkdir(exist_ok=False, parents=True)
    results, rejected = [], []
    for attempt in read(args.coverage)['attempts']:
        if attempt['state']['status'] != 'completed' or not attempt.get('online_verified'):
            continue
        for audit, metrics in attempt['audits'].items():
            if rejected_keys is not None and (attempt['batch'],attempt['job_id'],audit) not in rejected_keys:
                continue
            if combinations and (attempt['algorithm'], attempt['harness'],
                    attempt.get('audit_benchmarks_by_name', {}).get(audit)) not in combinations:
                continue
            if not verified_empty_ratio(args.component, metrics.get(args.component)):
                continue
            try:
                proof = verify(attempt, audit, args.component)
                path = args.output/f'replay-{len(results)+1:04d}.json'
                write_json(path, proof)
                results.append({**proof, 'replay': file_receipt(path)})
            except Exception as error:
                rejected.append({'batch': attempt['batch'], 'job_id': attempt['job_id'], 'audit': audit,
                                 'error_type': type(error).__name__, 'reason': str(error)})
    index = {'scope': 'read_only_native_regrade_and_metric_recalculation', 'model_calls': 0,
             'metric_values_changed': False, 'source_coverage': file_receipt(args.coverage),
             'results': results, 'rejected': rejected}
    write_json(args.output/'index.json', index)
    print({'verified_audits': len(results), 'rejected_audits': len(rejected), 'model_calls': 0})


if __name__ == '__main__':
    main()
