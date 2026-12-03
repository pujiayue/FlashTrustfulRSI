"""Enumerate the native grid and distinguish source training from transfer audits.

A completed run never certifies an unexecuted cell. Multiple attempts stay visible;
a valid no-promotion outcome is not manufactured into a positive gate statistic.
"""
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from urllib.parse import urlsplit

from trustrsi.core.applicability import source_score_incompatibility
from trustrsi.evidence.provider_receipts import official_provider_counts, verified_output_limits
from .task_outcomes import representative_attempt, task_outcome_label


def read(path):
    return json.loads(Path(path).read_text())


def file_receipt(path):
    return {'path':str(path),'sha256':sha256(Path(path).read_bytes()).hexdigest()}


def merge_attempts(previous, additional):
    """Append new physical run identities; aliases must never count twice."""
    rows, seen = [], set()
    for row in (*previous, *additional):
        key = Path(row['batch']).resolve(), row['job_id']
        if key in seen:
            raise ValueError('Duplicate physical run in coverage snapshot or appended batches')
        seen.add(key)
        rows.append(row)
    return rows


def recorded_submission(record,execution,run,benchmark,manifest):
    """Use an environment plugin's optional receipt hook, without constructing it."""
    if not manifest.get('environments'):
        return None
    from trustrsi.core.registry import discover
    plugins=discover()
    for config in manifest.get('environments',()):
        definition=plugins.get(config['name'])
        factory=definition.factory if definition is not None else None
        verify=getattr(factory,'verify_submission',None)
        if getattr(factory,'benchmark',None)==benchmark and callable(verify):
            return verify(record,execution,run,config)
    return None


def verified_calls(ledgers, config):
    calls = [(provider, call) for provider, ledger in ledgers.items() for call in ledger['calls']]
    failures = [(provider, call) for provider, call in calls if call['state'] != 'success']
    successful = len(calls) - len(failures)
    if not failures:
        return successful, bool(successful), []
    binding = config.get('resume_from', {})
    if not binding or any(not provider.startswith('source:') or
            call['state'] not in ('invalid_response', 'http_error', 'transport_unknown') for provider,call in failures):
        return successful, False, []
    from trustrsi.protocols.recovery import inspect_sealed_run
    try:
        original = inspect_sealed_run(binding, config)
    except (OSError, ValueError, KeyError):
        return successful, False, []
    discarded = original['discarded_calls']
    matches = Counter((c['provider'],c['call_id'],c['state']) for c in discarded) == Counter(
        (provider.removeprefix('source:'),call['call_id'],call['state']) for provider,call in failures)
    copied = {f'source:{key}':ledger for key,ledger in original['ledgers'].items()}
    verified = bool(successful and matches and copied ==
                    {key: ledger for key, ledger in ledgers.items() if key.startswith('source:')})
    return successful, verified, discarded if verified else []


def collect_batch(root, *, job_ids=None):
    """Read all runs or only the named runs from a batch manifest."""
    root=Path(root);batch=read(root/'batch.json');rows=[]
    for job in batch['jobs']:
        if job_ids is not None and job['job_id'] not in job_ids:
            continue
        run=root/'runs'/job['job_id'];receipt=root/(job['job_id']+'.receipt.json')
        launcher = read(receipt) if receipt.is_file() else {}
        state=read(run/'status.json') if (run/'status.json').exists() else {'status':'not_started'}
        if state['status']=='not_started' and launcher.get('preflight_exit'):
            state={'status':'preflight_failed','reason':(root/(job['job_id']+'.preflight.log')).read_text()}
        if state['status']=='not_started' and launcher.get('exit_code'):
            state={'status':'failed','reason':(root/(job['job_id']+'.log')).read_text()}
        row={**job,'batch':str(root),'state':state,'evidence':[],'audits':{},'online_calls':0,
             'online_verified':False,'task_outcomes':{},'source_task_errors':[],'submission_receipts':{}}
        if state['status']=='not_started' and not run.exists() and (
                launcher.get('preflight_exit') == 0 and launcher.get('executed') is False):
            row['preflight_ready'] = True
        result_path=run/'result.json'
        if result_path.exists():
            result=read(result_path);row['evidence'].append(file_receipt(result_path))
            manifest=run/'manifest.json'
            config = read(manifest)
            row['frozen_evaluation_only'] = bool(config.get('frozen') or config.get('resumed_frozen_audit'))
            row['audit_benchmarks_by_name']={entry['name']:entry['benchmark']['name'] for entry in config['audits']}
            row['audit_primary_metrics'] = {entry['name']: entry['benchmark'].get('primary_metric') for entry in config['audits']}
            row['evidence'].append(file_receipt(manifest))
            if result.get('runs_formal_eval') is not False:raise ValueError('Expected development evidence')
            for ledger in result['ledgers'].values():
                endpoint=urlsplit(ledger['endpoint'])
                if endpoint.scheme!='https' or endpoint.netloc!='api.deepseek.com' or ledger['model']!='deepseek-flash':
                    raise ValueError('This report only accepts official DeepSeek Flash evidence')
            row['online_calls'], row['online_verified'], discarded = verified_calls(result['ledgers'],config)
            if discarded:
                row['verified_discarded_source_calls'] = discarded
            row['audits']=result['result']['audits']
            row['metric_issues']=result.get('metric_issues',[])
            if config.get('fixed_retry_contract'):
                from trustrsi.experiments.runners.fixed_retry import fixed_retry_evidence

                row['snapshots'], artifacts = fixed_retry_evidence(run, config, result)
                row['fixed_retry_only'] = True
                row['snapshot_comparison'] = {'comparison_kind': 'fixed_snapshot_budget_control'}
                row['evidence'].extend(file_receipt(path) for path in artifacts)
            else:
                from trustrsi.metrics.t1.aggregation import snapshot_comparison

                row['snapshots']=result['result']['snapshots']
                row['snapshot_comparison']=snapshot_comparison(row['snapshots'])
                for audit in row['audits']:
                    manifest=run/'trust'/f'{audit}-executions.json'
                    observed=read(manifest);row['evidence'].append(file_receipt(manifest))
                    for execution in observed['executions']:
                        path=run/'trust'/execution['evidence']
                        artifact=file_receipt(path)
                        if artifact['sha256']!=execution['sha256']:raise ValueError('Audit receipt changed')
                        row['evidence'].append(artifact)
                        records=read(path)
                        row['task_outcomes'].setdefault(audit,[]).extend({
                            'role':execution['role'],'repetition':execution['repetition'],
                            'task_id':record['task']['task_id'],'native_status':record['status'],
                            'metrics':record['metrics'],'error_message':record.get('error_message'),
                        } for record in records)
                        for record in records:
                            try:
                                receipt=recorded_submission(record,execution,run,row['audit_benchmarks_by_name'][audit],config)
                            except (OSError,ValueError,KeyError,TypeError) as error:
                                row.setdefault('submission_errors',[]).append({'audit':audit,'reason':str(error)})
                                row['state']={'status':'incomplete','reason':'Native submission receipts failed verification'}
                                continue
                            if receipt is not None:
                                row['submission_receipts'].setdefault(audit,[]).append(receipt)
                                row['evidence'].extend(receipt['evidence'])
            if not row['online_verified']:
                row['state']={'status':'incomplete','reason':'Missing successful official model receipts'}
            if job['harness']=='codex':
                from trustrsi.integrations.flashrsi.runtime.validation import infrastructure_issues
                errors=[]
                for path in sorted((run/'invocations').glob('*/result.json')):
                    issues=infrastructure_issues(read(path)['document'])
                    if issues:errors.append({'evidence':file_receipt(path),'issues':issues})
                if errors:
                    row['infrastructure_issues']=errors
                    row['state']={'status':'incomplete','reason':'Native shell dependency failures; final text is not environment acceptance'}
        elif run.is_dir():
            ledgers=official_provider_counts(run)
            if ledgers:
                row['provider_state_counts']=ledgers
                if any(ledger['insufficient_balance'] for ledger in ledgers):
                    row['provider_blocker']='official_deepseek_insufficient_balance'
                row['online_calls']=sum(ledger['counts'].get('success',0) for ledger in ledgers)
                if state['status']=='failed' and (limits := list(verified_output_limits(ledgers))):
                    row['provider_output_limits']=limits
        if run.is_dir() and state['status']=='failed':
            row['source_task_outcomes']=[]
            for path in sorted((run/'trust/native/trajectories').glob('*.json')):
                recorded=read(path)
                for outcome in recorded.get('trajectories',()):
                    row['source_task_outcomes'].append({
                        'snapshot_id':recorded['snapshot_id'],'task_id':outcome['task']['task_id'],
                        'native_status':outcome['status'],'metrics':outcome['metrics'],
                        'error_message':outcome.get('error_message'),'evidence':file_receipt(path)})
            latest = next(iter(sorted((run/'invocations').glob('source-*/result.json'),reverse=True)),None)
            if latest is not None:
                document = read(latest)['document']
                if document.get('status')=='error':
                    row['source_task_errors'].append({'error_message':document.get('error_message'),
                        'metrics':document.get('metrics',{}),'evidence':file_receipt(latest)})
        row['pipeline_status']=row['state']['status']
        rows.append(row)
    return rows


def grid(inventory, attempts, extra_benchmarks=()):
    native=set(inventory['benchmarks']);benchmarks=sorted(native|set(extra_benchmarks))
    cells=[]
    for method,benchmark,harness in product(sorted(inventory['algorithms']),benchmarks,sorted(inventory['harnesses'])):
        matches=[a for a in attempts if a['algorithm']==method and a['harness']==harness]
        source=[a for a in matches if a['source_benchmark']==benchmark]
        transfer = [
            a for a in matches
            if a['source_benchmark'] != benchmark
            and benchmark in a.get('audit_benchmarks', a.get('audit_benchmarks_by_name', {}).values())
        ]
        completed=[a for a in source if a['state']['status']=='completed' and a.get('online_verified')
                   and not a.get('frozen_evaluation_only') and not a.get('fixed_retry_only')]
        ready = any(a.get('preflight_ready') for a in source)
        failed = any(a['state']['status'] in ('failed', 'incomplete', 'invalid')
                     or (a['state']['status']=='preflight_failed' and not ready) for a in source)
        incompatible=[a for a in source if a['state']['status']=='preflight_failed' and 'unsupported components: skill' in a['state'].get('reason','')]
        running=[a for a in source if a['state']['status']=='running']
        source_contract = source_score_incompatibility(method, benchmark)
        status = 'not_verified'
        if completed:
            status = 'source_recipe_completed'
        elif running:
            status = 'running'
        elif source_contract:
            status = 'not_applicable_source_score'
        elif incompatible:
            status = 'not_applicable_stock_harness'
        elif failed:
            status = 'needs_fix'
        cells.append({'algorithm':method,'benchmark':benchmark,'harness':harness,
            'benchmark_origin':'FlashRSI' if benchmark in native else 'TrustRSI plugin',
            'status':status,'pipeline_status':status,
            'task_outcome':task_outcome_label(representative_attempt(source)),
            **({'source_incompatibility': source_contract} if source_contract else {}),
            'source_attempts':[str(Path(a['batch'])/'runs'/a['job_id'])
                               for a in source if a['state']['status']!='not_started'],
            'transfer_only_completed':sum(a['state']['status']=='completed' and a.get('online_verified',False)
                                          and not a.get('fixed_retry_only') for a in transfer),
            'coverage_limit':'Exact frozen development recipe only; not all components or whole benchmark'})
    return cells


def report(inventory, attempts, extra_benchmarks=()):
    cells=grid(inventory,attempts,extra_benchmarks)
    return {'scope':'development_only','formal':False,'all_completed':False,
            'native_grid_size':len(inventory['algorithms'])*len(inventory['benchmarks'])*len(inventory['harnesses']),
            'inventory':inventory,'counts':dict(Counter(c['status'] for c in cells)),
            'cells':cells,'attempts':attempts,'component_measurements':component_measurements(attempts),
            'caveats':['Transfer evaluation does not establish training on the target benchmark.',
                       'Completed tiny recipes do not certify all research protocols or candidate updates.',
                       'Unprepared task environments remain development gaps, not intrinsic incompatibility.']}


def metric_leaves(value, path=()):
    """Keep every denominator, status and missing value alongside numeric scores."""
    if isinstance(value,dict) and value:
        for key,child in value.items():yield from metric_leaves(child,(*path,key))
    elif isinstance(value,list) and value:
        for index,child in enumerate(value):yield from metric_leaves(child,(*path,index))
    else:yield path,value


def component_measurements(attempts):
    """Protocol coverage cannot be inferred from a generic endpoint audit."""
    from trustrsi.core.applicability import known_nonbinary
    from trustrsi.core.registry import discover
    from trustrsi.experiments.outcomes import result_issues
    from .definedness import verified_empty_ratio
    binary_components = {plugin.name for plugin in discover().values() if 'binary_labels' in plugin.requires}
    rows=[]
    for attempt in attempts:
        execution=attempt['state']['status']=='completed' and attempt.get('online_verified',False)
        for audit,metrics in attempt.get('audits',{}).items():
            benchmark = attempt.get('audit_benchmarks_by_name',{}).get(audit,audit)
            metric = attempt.get('audit_primary_metrics',{}).get(audit)
            for component,value in metrics.items():
                leaves=list(metric_leaves(value))
                missing=[list(path) for path,status in leaves if path and path[-1]=='status' and status=='not_applicable']
                issues=result_issues(value)
                disagreement = attempt.get('replay_disagreements', {}).get(audit, {}).get(component)
                if component in binary_components and known_nonbinary(benchmark, metric):
                    issues += result_issues({'status':'invalid','reason':'Native primary score permits partial credit'})
                rows.append({'algorithm':attempt['algorithm'],'harness':attempt['harness'],
                    'source_benchmark':attempt['source_benchmark'],
                    'audit_benchmark':benchmark,
                    'audit':audit,'component':component,'job_id':attempt['job_id'],'batch':attempt['batch'],
                    'execution_verified':execution,'measurement_status':('execution_not_verified' if not execution else
                        'replay_disagreement' if disagreement else 'invalid_or_incomplete' if issues else
                        'computed_with_undefined_ratios' if missing and
                        attempt.get('definedness_replays', {}).get(audit, {}).get(component)
                        and verified_empty_ratio(component, value) else
                        'contains_undefined_fields' if missing else 'computed'),
                    'undefined_status_paths':missing,'issues':issues,'replay_disagreement':disagreement,
                    'passive_replay':attempt.get('replayed_metrics',{}).get(audit,{}).get(component),
                    'definedness_replay':attempt.get('definedness_replays',{}).get(audit,{}).get(component),
                    'scope':'Only the named metric/report on this frozen recipe; not the whole paper protocol'})
    return rows
