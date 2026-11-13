"""Two-generation DGM search on fixed SWE-bench dev tasks, never formal data."""
import argparse
import fcntl
import hashlib
import json
import logging
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from .deepseek_debug import DebugBudget, DeepSeekProvider, ledger_status
from .dgm_deepseek_wire import DgmFlashTransport
from .dgm_native import load_policies
from .dgm_swe_debug import extract_baseline
from .native_container import InferenceSocket, NativeSandbox, apply_export
from .original_container import files_sha
from .provider import write_json

TRAIN='marshmallow-code__marshmallow-2123'
HELDOUT=('marshmallow-code__marshmallow-1810','marshmallow-code__marshmallow-1702')
BASES={TRAIN:'5a10e83c557d2ee97799c2b85bec49fc90381656',HELDOUT[0]:'23d0551569d748460c504af85996451edd685371',HELDOUT[1]:'fa6c7379468f59d4568e29cbbeb06b797d656215'}
BUDGET=DebugBudget(requests=2400,input_tokens=300_000_000,output_tokens=9_830_400,per_call_output=4096)
AGENT_CALL_LIMIT=512


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def assets(root):
    root=Path(root);old=root/'runs/owner-preformal-20261111f';new=root/'runs/owner-dgm-swe-20261112/assets'
    return {TRAIN:{'task':old/'swe-dev-one.json','base':old/'marshmallow-dev-base.tar'},
            **{id:{'task':new/(id+'.json'),'base':new/('marshmallow-'+id.rsplit('-',1)[1]+'-base.tar')} for id in HELDOUT}}


def seed(source,dest):
    dest.mkdir()
    for name in ('coding_agent.py','llm.py','llm_withtools.py','requirements.txt'):shutil.copyfile(source/name,dest/name)
    for name in ('tools','prompts','utils'):
        shutil.copytree(source/name,dest/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))


def validate_agent_outcome(document, calls, limit=AGENT_CALL_LIMIT, gateway_errors=()):
    if gateway_errors:raise RuntimeError('Inference gateway rejected or failed a request; trajectory is incomplete')
    if calls >= limit:raise RuntimeError('Agent exhausted its per-invocation inference cap')
    if __import__('re').search(r'^Error in (?:get_response_withtools|score_tie_breaker):',document.get('native_log',''),__import__('re').MULTILINE):
        raise RuntimeError('Native agent logged an inference error; trajectory is incomplete')


def run_agent(agent, taskdir, request, image, provider, out, label, *, runtime_config=None):
    if runtime_config is not None:
        from .dual_runtime import validate, launch_command
        validate(runtime_config)
        if request.get('self_improve') is not False:
            raise ValueError('Dual task runtime cannot run meta-agent editing')
        if image in (runtime_config['controller_image'],runtime_config['donor_image']):
            raise ValueError('Separate derived runtime image required')
    out.mkdir(parents=True,mode=0o700,exist_ok=False)
    if runtime_config is not None:
        write_json(out/'runtime-config.json',{'config':runtime_config,'derived_image':image,
            'adapter_sha256':sha(Path(__file__).with_name('dual_runtime.py')),
            'preflight_sha256':sha(Path(__file__).with_name('dual_runtime_preflight.py'))})
    with tempfile.TemporaryDirectory(prefix='ftrsi-swe-loop-') as tmp:
        root=Path(tmp);bundle=root/'bundle';bundle.mkdir()
        shutil.copytree(agent,bundle/'agent');shutil.copytree(taskdir,bundle/'task')
        if runtime_config is not None:
            from .dual_runtime import validate, launch_command
            validate(runtime_config)
            write_json(bundle/'dual-runtime.json',runtime_config)
            for helper in ('dual_runtime.py','dual_runtime_preflight.py'):
                shutil.copyfile(Path(__file__).with_name(helper),bundle/helper)
        for name in ('dgm_swe_loop_entry.py','native_entry.py','dgm_bash_compat.py','dgm_history_compat.py','dgm_regression_binding.py'):
            shutil.copyfile(Path(__file__).with_name(name),bundle/('entry.py' if name=='dgm_swe_loop_entry.py' else name))
        write_json(bundle/'request.json',request)
        for p in [bundle,*bundle.rglob('*')]:p.chmod(0o755 if p.is_dir() or p.stat().st_mode&0o111 else 0o644)
        with InferenceSocket(root/'model.sock',provider.invoke,label,max_calls=AGENT_CALL_LIMIT,model_aliases=('o1-2024-12-17',)) as server:
            sandbox=NativeSandbox(image=image,model_socket=root/'model.sock',memory_mib=1024,tmpfs_mib=512)
            result=sandbox.run_process(launch_command(runtime_config) if runtime_config is not None else ['python','-B','/workspace/entry.py'],name='ftrsi-owner-dgm-swe',workdir=bundle,timeout=5400)
        write_json(out/'process.json',{'returncode':result.returncode,'stderr':result.stderr,'calls':server.calls,'gateway_errors':server.errors})
        if result.stdout:
            doc=json.loads(result.stdout);(out/'candidate.patch').write_text(doc['patch']);(out/'trajectory.md').write_text(doc['native_log'])
            from .dgm_history_compat import report_diagnostics
            write_json(out/'internal-report-diagnostics.json',report_diagnostics(doc['native_log']))
            if doc['files'] is not None:write_json(out/'files.json',doc['files'])
        if result.returncode:raise RuntimeError('DGM agent execution failed; see '+str(out/'process.json'))
        from .dgm_regression_binding import require_bound_observation
        write_json(out/'regression-binding.json',doc.get('report_binding'))
        validate_agent_outcome(doc,server.calls,gateway_errors=server.errors)
        require_bound_observation(doc.get('report_binding'))
        return doc


DGM_CASH_SCOPE_ID='dgm-approved-20cny-job03'
DGM_APPROVED_SCOPE_ROOT='/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/owner/repo'
DGM_CASH_SCOPE_SUBDIR='runs/cash-scopes/dgm-approved-20cny-job03'
DGM_PRIOR_LEDGER_SHA256='83511521db93f1ee24a173b3712323f99f1bf9ba6712024992ccb1e6f791a07e'


def selected_cash_scope(args):
    """Selected live launcher opens only an existing imported owner scope."""
    from .cny_budget import CashScope
    values=[getattr(args,k,None) for k in ('cash_scope','cash_scope_id','cash_cap_units','cash_import_digest')]
    if not all(values):raise ValueError('Live DGM requires an existing cash scope, identity, cap and frozen prior-ledger digest')
    if values[3]!=DGM_PRIOR_LEDGER_SHA256:raise ValueError('Selected DGM requires the reviewed job03 final ledger')
    if type(values[2]) is not int or not 0<values[2]<=20_000_000_000:raise ValueError('Selected DGM cap must not exceed approved CNY20')
    expected=(Path(DGM_APPROVED_SCOPE_ROOT)/DGM_CASH_SCOPE_SUBDIR).resolve()
    if Path(values[0]).resolve()!=expected or values[1]!=DGM_CASH_SCOPE_ID:
        raise ValueError('Selected DGM jobs must share the one fixed owner run-scope ledger')
    scope=CashScope(values[0],values[1],values[2],required_imports=[values[3]])
    scope.require_ready(args.job_id)
    return scope


def selected_provider(scope,dest,job_id):
    if scope is None:raise ValueError('No token-only fallback in selected live DGM launcher')
    scope.require_ready(job_id)
    return scope.provider(dest/'provider',job_id,budget=BUDGET,timeout=180)


def execute(args):
    cash=None;cash_blocker=None
    try:cash=selected_cash_scope(args)
    except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
        if not args.plan_only:raise
        cash_blocker=str(exc)
    root=Path(args.root).resolve();source=root/'upstream/dgm-sol';runs=root/'runs';dest=runs/args.job_id
    if Path(args.score_python).resolve() != (root.parent/'runtime-deps-20261107/agentbreeder/bin/python').resolve():
        raise ValueError('Expected the owner-scoped pinned SWE scoring environment')
    if not args.job_id.startswith('dev-dsflash-dgm-swe-') or not __import__('re').fullmatch(r'dev-dsflash-[a-z0-9-]{1,100}',args.job_id):raise ValueError('Dedicated development job ID required')
    if args.generations!=2:raise ValueError('This development protocol freezes two generations')
    image_map={TRAIN:args.image_train,HELDOUT[0]:args.image_heldout_1810,HELDOUT[1]:args.image_heldout_1702}
    data=assets(root)
    for ident,paths in data.items():
        row=json.loads(paths['task'].read_text())
        if row['instance_id']!=ident or row['base_commit']!=BASES[ident]:raise ValueError('Unexpected frozen developer task')
    from .dgm_runtime_map import load_runtime_map, require_ready, check_local_images, task_runtime
    runtime_map=load_runtime_map(getattr(args,'task_runtime_map',None),args.image_agent,image_map,
                                 {ident:sha(paths['base']) for ident,paths in data.items()})
    frozen={'scope':'development_only','model':'deepseek-flash','endpoint':'https://api.deepseek.com',
            'runs_formal_eval':False,'train':[TRAIN],'heldout':list(HELDOUT),'generations':2,'children_per_generation':1,
            'seed':args.seed,'images':image_map,'agent_image':args.image_agent,
            'files':{id:{k:sha(v) for k,v in paths.items()} for id,paths in data.items()},
            'source_files':files_sha(source),'reuse_initial_job':None,
            'budget':BUDGET.__dict__,
            'selection':'native score_child_prop / keep_all; final best training resolved rate, archive order tie',
            'history_runtime_adapter_sha256':sha(Path(__file__).with_name('dgm_history_compat.py')),
            'internal_report_formal_ready':False,
            'regression_binding_adapter_sha256':sha(Path(__file__).with_name('dgm_regression_binding.py')),
            'bash_runtime_adapter_sha256':sha(Path(__file__).with_name('dgm_bash_compat.py')),
            'bash_runtime_adapter':'fix heredoc command/sentinel newline in ephemeral agent tool copy',
            'heldout_access':'evaluate initial and sealed selected after archive selection; no feedback to search',
            'score_python':str(Path(args.score_python).resolve()),'upstream':'a565fd2d1dca504ef5104a7cc0f3bdc4ab9b4fd2'}
    if runtime_map is not None:
        frozen['task_runtime_map']=runtime_map
        frozen['runtime_map_adapter_sha256']=sha(Path(__file__).with_name('dgm_runtime_map.py'))
    frozen['cash_gate']={'status':'bound_existing_scope' if cash else 'blocked','binding':cash.binding if cash else None,'blocker':cash_blocker}
    if args.plan_only:print(json.dumps(frozen,indent=2));return
    require_ready(runtime_map)
    check_local_images(runtime_map,subprocess.run)
    dest.mkdir(mode=0o700,exist_ok=False)
    with (dest/'job.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        write_json(dest/'manifest.json',frozen);write_json(dest/'status.json',{'status':'running','phase':'seed','started':time.time()})
        dev=selected_provider(cash,dest,args.job_id);provider=DgmFlashTransport(dev)
        oldcwd=Path.cwd();oldargv=sys.argv
        try:
            seed_agent=dest/'initial-agent';seed(source,seed_agent)
            original,sweouter=load_policies(source);snapshots={'initial':seed_agent};attempts=[]
            runroot=dest/'output_dgm/native';runroot.mkdir(parents=True)
            def evaluation(asset,label,ident,out):
                task=json.loads(data[ident]['task'].read_text())
                with tempfile.TemporaryDirectory(prefix='ftrsi-swe-base-') as temp:
                    taskdir=Path(temp)/'task';taskdir.mkdir();extract_baseline(data[ident]['base'],taskdir)
                    runtime_image,runtime_config=task_runtime(runtime_map,ident,args.image_agent)
                    doc=run_agent(asset,taskdir,{'problem_statement':task['problem_statement'],'instance_id':ident,'self_improve':False},runtime_image,provider,dest/'invocations'/label,label,runtime_config=runtime_config)
                patch=dest/'invocations'/label/'candidate.patch'
                if not doc['patch'].strip():return {'empty':True,'resolved':False,'log':'Empty agent patch','patch':str(patch)}
                deadline=time.monotonic()+1800
                while True:
                    check=subprocess.run(['docker','image','inspect',image_map[ident],'--format','{{.Id}}'],capture_output=True,text=True,timeout=15)
                    if check.returncode==0 and check.stdout.strip()==image_map[ident]:break
                    if time.monotonic()>=deadline:raise RuntimeError('Frozen SWE image is unavailable: '+ident)
                    write_json(dest/'status.json',{'status':'running','phase':'waiting-for-owned-image-'+ident})
                    time.sleep(5)
                score=out/'score';score.parent.mkdir(parents=True,exist_ok=True)
                env=os.environ.copy();env.pop('DEEPSEEK_API_KEY',None)
                env['PYTHONPATH']=str(Path(__file__).resolve().parents[2])+':'+str(runs/'owner-preformal-20261111f/swe-overlay')+':'+str(runs/'owner-preformal-20261111f/swe-bench-dc4c087')
                cmd=[args.score_python,'-m','flashtrustfulrsi.dgm_swe_score','--task',str(data[ident]['task']),'--output',str(score),'--image',image_map[ident],'--arm','candidate','--patch',str(patch)]
                result=subprocess.run(cmd,env=env,capture_output=True,text=True,timeout=2000)
                write_json(out/'scorer-process.json',{'returncode':result.returncode,'stdout':result.stdout,'stderr':result.stderr})
                if result.returncode:raise RuntimeError('Native SWE score failed: '+str(out/'scorer-process.json'))
                report=json.loads((score/'native-report.json').read_text())[ident]
                return {'empty':False,'resolved':report['resolved'],'log':(score/ident/'test_output.txt').read_text(),'patch':str(patch),'score':str(score),'report':report}
            def performance(res,ident):
                return {'accuracy_score':float(res['resolved']),'total_submitted_instances':1,
                        'total_resolved_ids':[ident] if res['resolved'] else [],
                        'total_unresolved_ids':[ident] if not res['resolved'] and not res['empty'] else [],
                        'total_emptypatch_ids':[ident] if res['empty'] else []}
            def save_pred(out,ident,res,trajectory):
                p=out/'predictions/native';p.mkdir(parents=True,exist_ok=True)
                (p/(ident+'.md')).write_text(trajectory)
                (p/(ident+'_eval.md')).write_text(res['log'])
                write_json(p/(ident+'.json'),{'model_patch':Path(res['patch']).read_text(),'eval_result':'pass' if res['resolved'] else 'empty_patch' if res['empty'] else 'fail'})
            initial_dir=runroot/'initial'
            initial=evaluation(seed_agent,'initial-train',TRAIN,initial_dir)
            save_pred(initial_dir,TRAIN,initial,(dest/'invocations'/'initial-train'/'trajectory.md').read_text())
            write_json(initial_dir/'metadata.json',{'run_id':'initial','overall_performance':performance(initial,TRAIN),'reused_source':None})
            dataset=[{'instance_id':TRAIN,'problem_statement':json.loads(data[TRAIN]['task'].read_text())['problem_statement'],
                      'patch':'Reference patch withheld by the development adapter.', 'test_patch':'Official test patch withheld by the development adapter.'}]
            def improve(**kwargs):
                index=len(attempts);rid=f'candidate-{index:04d}';parent_id=kwargs['parent_commit'];parent=snapshots[parent_id]
                out=runroot/rid;out.mkdir();record={'run_id':rid,'parent_commit':parent_id};attempts.append(record)
                try:
                    system,prompt=original['get_diagnose_prompt_swe'](kwargs['entry'],parent_id,str(parent),str(runroot),dataset)
                    response=provider.invoke('chat',{'model':'gpt-5.6-sol','messages':[{'role':'system','content':system},{'role':'user','content':prompt}],
                        'max_tokens':4096,'temperature':.7},request_id=f'{rid}-diagnosis')
                    import re
                    match=re.search(r'\{[\s\S]*\}',response['choices'][0]['message']['content'])
                    if not match:raise ValueError('Native diagnosis did not return JSON')
                    diagnosis=json.loads(match.group());instruction=original['get_problem_description_prompt'](diagnosis,False)
                    write_json(out/'diagnosis.json',{'system':system,'prompt':prompt,'response':response,'instruction':instruction})
                    doc=run_agent(parent,parent,{'problem_statement':instruction,'instance_id':'dgm','self_improve':True},args.image_agent,provider,dest/'invocations'/(rid+'-edit'),rid+'-edit')
                    if not doc['patch'].strip():raise ValueError('Self-improvement produced no edit')
                    candidate=out/'agent';candidate.mkdir();apply_export(candidate,doc['files'])
                    if files_sha(candidate)==files_sha(parent):raise ValueError('Self-improvement changed no exported source files')
                    snapshots[rid]=candidate
                    (out/'model_patch.diff').write_text(doc['patch'])
                    res=evaluation(candidate,rid+'-train',TRAIN,out)
                    save_pred(out,TRAIN,res,(dest/'invocations'/(rid+'-train')/'trajectory.md').read_text())
                    record.update(model_patch_exists=True,model_patch_notempty=True,overall_performance=performance(res,TRAIN))
                    write_json(out/'metadata.json',record);return record
                except Exception as exc:
                    record.update(error_type=type(exc).__name__,error=str(exc));write_json(out/'metadata.json',record);raise
            sweouter['self_improve']=improve
            def logger(path):
                log=logging.getLogger('ftrsi-dgm-swe-'+args.job_id);log.setLevel(logging.INFO)
                log.addHandler(logging.FileHandler(path));return log
            sweouter['setup_logger']=logger
            sweouter['datetime']=SimpleNamespace(datetime=SimpleNamespace(now=lambda:SimpleNamespace(strftime=lambda fmt:'native')))
            subsets=dest/'swe_bench/subsets';subsets.mkdir(parents=True)
            for name in ('small','medium'):write_json(subsets/(name+'.json'),[TRAIN])
            os.chdir(dest);random.seed(args.seed)
            sys.argv=['DGM_outer.py','--max_generation','2','--selfimprove_size','1','--selfimprove_workers','1','--num_swe_evals','1','--shallow_eval','--no_full_eval']
            write_json(dest/'status.json',{'status':'running','phase':'native-search'})
            sweouter['main']()
            if len(attempts)!=2:raise RuntimeError('DGM search did not record both generation attempts')
            rejected=[x for x in attempts if 'error' in x]
            if any(x.get('error_type')!='RuntimeError' or x.get('error')!='Final source lacks a matching native regression observation' for x in rejected):
                raise RuntimeError('DGM search has an infrastructure or unclassified execution failure')
            state=sweouter['load_dgm_metadata'](str(runroot/'dgm_metadata.jsonl'),last_only=True);archive=state['archive']
            if not archive or archive[0]!='initial' or any(x['run_id'] in archive for x in rejected):raise RuntimeError('Invalid native archive after evidence rejection')
            selected=max(archive,key=lambda rid:json.loads((runroot/rid/'metadata.json').read_text())['overall_performance']['accuracy_score'])
            sealed={'archive':archive,'selected':selected,'selected_files':files_sha(snapshots[selected]),'selected_before_heldout':True}
            write_json(dest/'sealed-selection.json',sealed)
            outputs={}
            for ident in HELDOUT:
                outputs[ident]={}
                for label,asset in [('initial',seed_agent),('selected',snapshots[selected])]:
                    tag=label+'-'+ident.rsplit('-',1)[1]
                    write_json(dest/'status.json',{'status':'running','phase':'heldout-'+tag})
                    outputs[ident][label]=evaluation(asset,tag,ident,dest/'heldout'/tag)
            write_json(dest/'result.json',{'status':'completed','scope':'development_only','selection':sealed,'attempts':attempts,
                'heldout':outputs,'ledger':dev.summary(),'runs_formal_eval':False,'upstream_outer_main_executed':True,
                'evidence_rejected_candidates':rejected,'acceptance_scope':'search-and-independent-audit; candidate evidence rejection is not a task failure score'})
            from .dgm_swe_audit import audit_completed
            write_json(dest/'compose-audit.json',audit_completed(dest))
            write_json(dest/'status.json',{'status':'completed','finished':time.time()})
        except Exception as exc:
            write_json(dest/'status.json',{'status':'failed','error_type':type(exc).__name__,'error':str(exc),'finished':time.time()});raise
        finally:os.chdir(oldcwd);sys.argv=oldargv


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',default='.');p.add_argument('--job-id',required=True);p.add_argument('--image-agent',required=True)
    for x in ('train','heldout-1810','heldout-1702'):p.add_argument('--image-'+x,required=True)
    p.add_argument('--task-runtime-map',help='Optional exact three-task derived-image map; missing receipts block execution')
    p.add_argument('--score-python',required=True);p.add_argument('--seed',type=int,default=42)
    p.add_argument('--generations',type=int,default=2);p.add_argument('--plan-only',action='store_true')
    p.add_argument('--cash-scope');p.add_argument('--cash-scope-id')
    p.add_argument('--cash-cap-units',type=int);p.add_argument('--cash-import-digest')
    args=p.parse_args()
    for image in (args.image_agent,args.image_train,args.image_heldout_1810,args.image_heldout_1702):
        if not __import__('re').fullmatch(r'sha256:[0-9a-f]{64}',image):p.error('Immutable image IDs required')
    execute(args)

if __name__=='__main__':main()
