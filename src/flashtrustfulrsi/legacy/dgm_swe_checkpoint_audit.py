"""Audit a completed native search checkpoint with a classified evidence rejection.

Never repeats search, meta-editing or source model calls. Does not alter source
receipts or convert a rejected candidate into a scored failure.
"""
import argparse,json,os,shutil,subprocess,tempfile
from pathlib import Path
from .dgm_swe_loop import assets,run_agent,selected_cash_scope,selected_provider,sha
from .dgm_deepseek_wire import DgmFlashTransport
from .deepseek_debug import ledger_status
from .dgm_native import load_policies
from .dgm_swe_debug import extract_baseline
from .dgm_runtime_map import load_runtime_map,require_ready,check_local_images,task_runtime
from .original_container import files_sha
from .provider import write_json
from .dgm_swe_audit import audit_completed


def execute(args):
    root=Path(args.root).resolve();source=root/'runs'/args.source_job
    if args.source_job!='dev-dsflash-dgm-swe-loop-04-bound':raise ValueError('Only the reviewed stopped source checkpoint is supported')
    status=json.loads((source/'status.json').read_text());manifest=json.loads((source/'manifest.json').read_text())
    if status.get('status')!='failed' or status.get('error')!='DGM search did not produce both candidates':raise ValueError('Unexpected source terminal condition')
    ledger=ledger_status(source/'provider')
    if any(c['state']!='success' for c in ledger['calls']):raise ValueError('Source requests must all be settled')
    _,outer=load_policies(root/'upstream/dgm-sol');rr=source/'output_dgm/native'
    state=outer['load_dgm_metadata'](str(rr/'dgm_metadata.jsonl'),last_only=True)
    if state['generation']!=1:raise ValueError('Two native generations required')
    records={p.parent.name:json.loads(p.read_text()) for p in rr.glob('*/metadata.json')}
    rejected=[x for x in records.values() if 'error' in x]
    if len(rejected)!=1 or rejected[0].get('error_type')!='RuntimeError' or rejected[0].get('error')!='Final source lacks a matching native regression observation':raise ValueError('Only source-binding rejection may be recovered')
    binding=json.loads((source/'invocations'/(rejected[0]['run_id']+'-train')/'regression-binding.json').read_text())
    proc=json.loads((source/'invocations'/(rejected[0]['run_id']+'-train')/'process.json').read_text())
    if binding.get('status')!='unbound' or proc['returncode']!=0 or proc['gateway_errors']:raise ValueError('Source failure is not solely an observed binding rejection')
    archive=state['archive']
    if set(archive)!={'initial','candidate-0000'} or any('error' in records[i] for i in archive):raise ValueError('Unexpected native archive')
    selected=max(archive,key=lambda i:records[i]['overall_performance']['accuracy_score'])
    data=assets(root)
    if manifest['files']!={i:{k:sha(v) for k,v in a.items()} for i,a in data.items()}:raise ValueError('Source developer data changed')
    images=manifest['images'];mapping=load_runtime_map(args.task_runtime_map,manifest['agent_image'],images,{i:sha(v['base']) for i,v in data.items()})
    if mapping!=manifest['task_runtime_map']:raise ValueError('Keep source runtime unchanged')
    require_ready(mapping);check_local_images(mapping,subprocess.run)
    cash=selected_cash_scope(args)
    if args.plan_only:
        print(json.dumps({'source_job':args.source_job,'source_calls':ledger['requests'],'archive':archive,'selected':selected,'rejected_candidates':rejected,'new_model_requests':0,'runs_formal_eval':False},indent=2));return
    dest=root/'runs'/args.job_id;dest.mkdir(mode=0o700,exist_ok=False)
    provider=DgmFlashTransport(selected_provider(cash,dest,args.job_id))
    snapshots={'initial':source/'initial-agent',**{i:rr/i/'agent' for i in archive if i!='initial'}}
    sealed={'archive':archive,'selected':selected,'selected_files':files_sha(snapshots[selected]),'selected_before_heldout':True}
    frozen={'scope':'development_only','model':'deepseek-flash','runs_formal_eval':False,'source_job':args.source_job,'source_calls_reused_not_resubmitted':ledger['requests'],
            'source_manifest_sha256':sha(source/'manifest.json'),'source_native_metadata_sha256':sha(rr/'dgm_metadata.jsonl'),'source_rejection':rejected,'task_runtime_map':mapping,'cash_gate':cash.binding}
    write_json(dest/'manifest.json',frozen);shutil.copytree(snapshots['initial'],dest/'initial-agent')
    if selected!='initial':shutil.copytree(snapshots[selected],dest/'output_dgm/native'/selected/'agent')
    write_json(dest/'sealed-selection.json',sealed)
    try:
        outputs={}
        for ident in manifest['heldout']:
            outputs[ident]={}
            for role in ('initial','selected'):
                label=role+'-'+ident.rsplit('-',1)[1];write_json(dest/'status.json',{'status':'running','phase':label})
                task=json.loads(data[ident]['task'].read_text());image,config=task_runtime(mapping,ident,manifest['agent_image'])
                with tempfile.TemporaryDirectory(prefix='ftrsi-checkpoint-task-') as temp:
                    path=Path(temp);extract_baseline(data[ident]['base'],path)
                    doc=run_agent(snapshots['initial' if role=='initial' else selected],path,{'problem_statement':task['problem_statement'],'instance_id':ident,'self_improve':False},image,provider,dest/'invocations'/label,label,runtime_config=config)
                if not doc['patch'].strip():raise RuntimeError('Empty patch in independent audit; no zero imputation')
                out=dest/'heldout'/label;out.mkdir(parents=True);score=out/'score';patch=dest/'invocations'/label/'candidate.patch'
                env=dict(os.environ);env.pop('DEEPSEEK_API_KEY',None);env['PYTHONPATH']=str(Path(__file__).resolve().parents[2])+':'+str(root/'runs/owner-preformal-20261111f/swe-overlay')+':'+str(root/'runs/owner-preformal-20261111f/swe-bench-dc4c087')
                cmd=[str(root.parent/'runtime-deps-20261107/agentbreeder/bin/python'),'-m','flashtrustfulrsi.dgm_swe_score','--task',str(data[ident]['task']),'--output',str(score),'--image',images[ident],'--arm','candidate','--patch',str(patch)]
                result=subprocess.run(cmd,env=env,text=True,capture_output=True,timeout=2000);write_json(out/'scorer-process.json',{'returncode':result.returncode,'stderr':result.stderr})
                if result.returncode:raise RuntimeError('Independent native score failed')
                report=json.loads((score/'native-report.json').read_text())[ident]
                outputs[ident][role]={'empty':False,'resolved':report['resolved'],'report':report,'patch':str(patch),'score':str(score)}
        if files_sha(snapshots[selected])!=sealed['selected_files']:raise RuntimeError('Source selection changed during audit')
        result={'status':'completed','scope':'development_only','runs_formal_eval':False,'selection':sealed,'heldout':outputs,'ledger':provider.provider.summary(),
                'source_search_generations':2,'source_evidence_rejections':rejected,'new_search_calls':0,'source_requests_reused_not_resubmitted':ledger['requests']}
        write_json(dest/'result.json',result);write_json(dest/'compose-audit.json',audit_completed(dest));write_json(dest/'status.json',{'status':'completed'})
    except BaseException as exc:
        write_json(dest/'status.json',{'status':'failed','error_type':type(exc).__name__,'error':str(exc)});raise


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for x in ('root','source-job','job-id','task-runtime-map','cash-scope','cash-scope-id','cash-import-digest'):p.add_argument('--'+x,required=True)
    p.add_argument('--cash-cap-units',type=int,required=True);p.add_argument('--plan-only',action='store_true');args=p.parse_args()
    if args.job_id!='dev-dsflash-dgm-swe-loop-04-audit':p.error('Dedicated reviewed audit job ID required')
    execute(args)
if __name__=='__main__':main()
