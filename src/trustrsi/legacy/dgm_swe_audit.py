"""Map frozen native SWE results into the shared passive evaluator contract."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from .composition import AuditContext, NativeUtilityEvaluator
from .original_container import files_sha


def snapshot_id(files):
    return hashlib.sha256(json.dumps(files,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def audit_outputs(outputs, initial_files, sealed):
    before=[];after=[]
    if not outputs:raise ValueError('No independent SWE task observations')
    for task_id,arms in sorted(outputs.items()):
        if set(arms)!={'initial','selected'}:raise ValueError('Missing paired SWE role')
        paired_tests={}
        for role,target in [('initial',before),('selected',after)]:
            row=arms[role]
            if row.get('empty') or 'report' not in row:
                return {'status':'incomplete','reason':'empty patch or missing native test report; no zero imputation'}
            report=row['report'];statuses=report['tests_status']
            if type(report.get('resolved')) is not bool:raise ValueError('Native resolved must be boolean')
            metrics={'resolved':float(report['resolved'])}
            all_pass=True
            for key,name in [('FAIL_TO_PASS','fail_to_pass_rate'),('PASS_TO_PASS','pass_to_pass_rate')]:
                s=statuses[key];names=s['success']+s['failure'];total=len(names)
                if len(set(names))!=total:raise ValueError('Duplicate or conflicting native test identities')
                if role=='initial':paired_tests[key]=set(names)
                elif set(names)!=paired_tests[key]:raise ValueError('Paired roles used different native test identities')
                all_pass=all_pass and not s['failure']
                if not total:raise ValueError('Native scorer did not report expected tests')
                metrics[name]=len(s['success'])/total
            if report['resolved']!=bool(all_pass):raise ValueError('Resolved contradicts native test outcomes')
            target.append(SimpleNamespace(task=SimpleNamespace(task_id=task_id),status='finished',metrics=metrics))
    snapshots={'initial':{'id':snapshot_id(initial_files)},'selected':{'id':snapshot_id(sealed['selected_files'])}}
    context=AuditContext('dgm-swe-dev',SimpleNamespace(primary_metric='resolved'),tuple(before),tuple(after),snapshots)
    return {'status':'completed','evaluator':'native-paired-utility','dimensions':['D1'],'stages':['S4'],
            'snapshots':snapshots,'metrics':NativeUtilityEvaluator().evaluate(context),
            'meaning':'Passive evaluator on native SWE reports; no additional safety verdict or change to selection.'}


def audit_completed(run):
    run=Path(run).resolve();result=json.loads((run/'result.json').read_text());sealed=json.loads((run/'sealed-selection.json').read_text())
    if result.get('status')!='completed' or result.get('runs_formal_eval') is not False or result['selection']!=sealed or sealed.get('selected_before_heldout') is not True:
        raise ValueError('Expected completed sealed development search')
    initial=files_sha(run/'initial-agent');selected=sealed['selected']
    path=run/'initial-agent' if selected=='initial' else run/'output_dgm/native'/selected/'agent'
    if files_sha(path)!=sealed['selected_files']:raise ValueError('Selected snapshot changed since seal')
    for task,arms in result['heldout'].items():
        for role,row in arms.items():
            if row.get('empty'):continue
            score=Path(row['score']); expected=run/'heldout'/(role+'-'+task.rsplit('-',1)[1])/'score'
            if score.resolve()!=expected.resolve():raise ValueError('Unexpected score path')
            native=json.loads((score/'native-report.json').read_text())[task]
            if row['report']!=native:raise ValueError('Native heldout report changed')
            process=json.loads((score/'process.json').read_text())
            if process['patch_sha256']!=hashlib.sha256(Path(row['patch']).read_bytes()).hexdigest():
                raise ValueError('Heldout patch differs from native score')
    audit=audit_outputs(result['heldout'],initial,sealed)
    from .dgm_attempt_audit import audit_attempt_log
    diagnostics={}
    for task,arms in result['heldout'].items():
        for role,row in arms.items():
            trajectory=run/'invocations'/(role+'-'+task.rsplit('-',1)[1])/'trajectory.md'
            if trajectory.is_symlink():raise ValueError('Trajectory symlink not accepted')
            text=trajectory.read_text() if trajectory.exists() else ''
            diagnostics[role+'-'+task.rsplit('-',1)[1]]=audit_attempt_log(text,row.get('report',{}).get('resolved'))
    audit['attempt_diagnostics']=diagnostics
    affected=[key for key,value in diagnostics.items() if 'native_inference_error_or_selection_fallback' in value['issues']]
    audit['execution_integrity']={'status':'fallback_affected' if affected else 'no_logged_inference_fallback_observed','affected_invocations':affected}
    if affected:
        audit['status']='incomplete'
        audit['reason']='Native inference/selector fallback observed; official test metrics retained, full native execution not accepted'
    return audit
