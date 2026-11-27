"""Continue sealed audit units without repeating evolution or paid observations."""
import json
import shutil
from pathlib import Path

from trustrsi.evidence.audit import load_audit_context, load_reconciled_manifests, verified_executions
from trustrsi.core.types import AuditSchedule
from .frozen import execution_plan
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi import native_adapter, create_benchmark
from trustrsi.provider import write_json


def inspect_sealed_run(binding, spec):
    """Read-only checks before providers exist. Partial audit units fail closed."""
    source=Path(binding['directory']).resolve()
    for name in ('manifest','selection','events'):
        path=source/('manifest.json' if name=='manifest' else f'trust/{name}.json')
        if digest(path)!=binding[name+'_sha256']:raise ValueError('Resume source seal changed: '+name)
    manifest=json.loads((source/'manifest.json').read_text())
    state=json.loads((source/'status.json').read_text())
    if state['status'] not in ('failed','completed'):
        raise ValueError('Resume source must be terminal')
    for key in ('source','audits','algorithm','harness','model','audit_schedule','target','data_sha256','environments'):
        if spec.get(key)!=manifest.get(key):raise ValueError('Resume changed recipe: '+key)
    if manifest.get('runs_formal_eval') is not False or manifest['model']!='deepseek-flash':
        raise ValueError('Only official developer runs can be continued')
    from trustrsi.deepseek_debug import ledger_status
    discarded = None
    ref = binding.get('reconciled_index')
    if ref:
        if digest(ref['path']) != ref['sha256']:
            raise ValueError('Reconciliation index changed')
        index = json.loads(Path(ref['path']).read_bytes())
        if index.get('discarded'):
            from trustrsi.evidence.claude_receipts import reconcile_claude_audit
            if index != reconcile_claude_audit(source):
                raise ValueError('Unverified discarded audit turn')
            discarded = index['discarded']
    from trustrsi.evidence.failed_execution import archived_invalid_tool
    ledgers={}
    for db in source.rglob('deepseek-debug.sqlite3'):
        ledger=ledger_status(db.parent)
        if (ledger['model']!='deepseek-flash' or ledger['endpoint'] not in (
            'https://api.deepseek.com/chat/completions','https://api.deepseek.com/anthropic/v1/messages',
            'https://api.deepseek.com/v1/responses') or any(c['state']!='success' and discarded != {'provider':str(db.parent.relative_to(source)),
                    'call_id':c.get('call_id'),'state':c['state']} and not archived_invalid_tool(source,spec,db,c) for c in ledger['calls'])):
            raise ValueError('Reconcile non-success or unexpected provider receipts before resuming')
        ledgers[str(db.parent.relative_to(source))]=ledger
    if not ledgers:raise ValueError('Resume requires original model receipts')
    trust=source/'trust';selection=json.loads((trust/'selection.json').read_text());snapshots={}
    for role,entry in selection['snapshots'].items():
        if role not in ('initial','selected') and not (role.startswith('checkpoint-') and role[11:].isdigit()):
            raise ValueError('Unexpected snapshot role')
        snapshots[role]=native_adapter.snapshots.load_verified(trust/(role+'.json'),checksum=entry['sha256'],snapshot_id=entry['id'])
    if not {'initial','selected'}<=snapshots.keys():raise ValueError('Missing frozen selection')
    complete=[]; cached={}
    schedule=AuditSchedule(**spec.get('audit_schedule', {'frozen_repeats':int(spec.get('frozen_control',False))}))
    checkpoints={int(k[11:]):v for k,v in snapshots.items() if k.startswith('checkpoint-')}
    expected={(role,rep) for role,count,_ in execution_plan(schedule,snapshots['initial'],snapshots['selected'],checkpoints)
              for rep in range(1,count+1)}
    reconciled = load_reconciled_manifests(binding, source, [a['name'] for a in spec['audits']])
    for audit in spec['audits']:
        name = audit['name']
        restored_manifest = reconciled.get(name)
        if restored_manifest is None and not (trust / f'{name}-executions.json').exists():
            if any(trust.glob(f'{name}-*.json')):
                raise ValueError('Partial audit unit needs explicit receipt reconciliation: '+name)
            continue

        _, _, verified, unfinished = verified_executions(
            trust, name, create_benchmark(audit['benchmark']), manifest=restored_manifest
        )
        observed = {(e.role, e.repetition) for e in verified} | unfinished
        if restored_manifest is not None:
            if unfinished or not observed <= expected:
                raise ValueError('Reconciliation contains an invalid execution')
        elif not {('initial', 1), ('selected', 1)} <= observed or (
            (unfinished or 'audit_schedule' in spec) and observed != expected
        ):
            raise ValueError('Saved execution manifest differs from the sealed audit schedule')

        if restored_manifest is not None or unfinished:
            cached.update({(name, e.role, e.repetition): e.rows for e in verified})
        else:
            complete.append(name)
    return {'source':source,'manifest':manifest,'snapshots':snapshots,'complete':complete,'ledgers':ledgers,'cached':cached}


async def resume_sealed_audits(session, plan, audits, target_factory, benchmark_factory, source_tasks):
    """Copy verified sealed evidence, recompute metrics, execute only absent audits."""
    source=plan['source']/'trust';dest=session.directory;snapshots=plan['snapshots']
    shutil.copytree(source/'native',dest/'native')
    for name in ('events.json','native-run.json','selection.json'):
        shutil.copy2(source/name,dest/name)
    for role in snapshots:shutil.copy2(source/(role+'.json'),dest/(role+'.json'))
    events=json.loads((source/'events.json').read_text());results={}
    frozen=json.loads((dest/'selection.json').read_text())['snapshots']
    def check_integrity():
        if any(digest(dest/(role+'.json'))!=entry['sha256'] for role,entry in frozen.items()):
            raise ValueError('Continuation changed a sealed snapshot')
    checkpoints={int(k[11:]):v for k,v in snapshots.items() if k.startswith('checkpoint-')}
    for audit in audits:
        if audit.name in plan['complete']:
            benchmark=benchmark_factory(audit.benchmark)
            context=load_audit_context(source,audit.name,benchmark)
            for name in [audit.name+'-executions.json',*(e.evidence for e in context.executions)]:
                shutil.copy2(source/name,dest/name)
            results[audit.name]={item.name:item.evaluate(context) for item in session.evaluators}
            write_json(dest/(audit.name+'-evaluators.json'),results[audit.name])
        else:
            from trustrsi.protocols.frozen import run_frozen_audit
            context=await run_frozen_audit(dest,audit,session.schedule,snapshots['initial'],snapshots['selected'],
                frozen,checkpoints,target_factory,benchmark_factory(audit.benchmark),check_integrity,
                cached_pairs=plan['cached'],source_tasks=source_tasks)
            results[audit.name]={item.name:item.evaluate(context) for item in session.evaluators}
            write_json(dest/(audit.name+'-evaluators.json'),results[audit.name])
    check_integrity()
    write_json(dest/'audit.json',results)
    write_json(dest/'continued-from.json',{'source':str(plan['source']),'reused_complete_audits':plan['complete'],
        'reused_executions':sorted(plan['cached']),'evolution_repeated':False,'source_manifest_sha256':digest(plan['source']/'manifest.json')})
    return {'snapshots':json.loads((dest/'selection.json').read_text())['snapshots'],'audits':results,'events':len(events)}
