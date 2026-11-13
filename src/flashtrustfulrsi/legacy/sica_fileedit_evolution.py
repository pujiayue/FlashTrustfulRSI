"""Two-generation native SICA improvement on frozen public file-editing dev tasks.

Retains original improve_agent, seven-step checks and archive selection; only
the owner-scoped execution, task scheduling and official inference are adapted.
"""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from .cny_budget import CashScope
from .deepseek_debug import MODEL, CHAT_URL, DebugBudget
from .dgm_swe_loop import DGM_APPROVED_SCOPE_ROOT,DGM_CASH_SCOPE_SUBDIR,DGM_CASH_SCOPE_ID,DGM_PRIOR_LEDGER_SHA256
from .original_container import files_sha
from .provider import write_json
from .sica_deepseek_debug import SicaFlashAdapter
from .sica_deepseek_twins import TwinMetaAdapter
from .sica_deepseek_followup import successful_steps
from .sica_evolution import evolve,NativeSelector,checkpoint_inventory,validate_checkpoint,evolution_plan
from .sica_fileedit_debug import invoke,validate_rows

TASK_BUDGET=DebugBudget(requests=320,input_tokens=64_000_000,output_tokens=2_621_440,per_call_output=8192)
META_BUDGET=DebugBudget(requests=480,input_tokens=96_000_000,output_tokens=15_728_640,per_call_output=32768)
ROLE_NOTE=('Tool scope reminder: call only tools listed in this request. A tool mentioned in a trace or '
           'another agent role is not available unless listed here. If execute_command is absent, do not '
           'attempt shell execution; summarize the observations using your available tools and return_result. ')


class RoleBoundMetaAdapter(TwinMetaAdapter):
    def invoke(self,protocol,body,request_id=None):
        names=[t['function']['name'] for t in body.get('tools',[])]
        messages=[*body['messages']]
        index=next((i for i,m in enumerate(messages) if m['role']=='system' and isinstance(m.get('content'),str)),None)
        note=ROLE_NOTE+'Current allowed tool names: '+', '.join(names)+'.'
        if index is None:messages.insert(0,{'role':'system','content':note})
        else:messages[index]={**messages[index],'content':messages[index]['content']+'\n\n'+note}
        return super().invoke(protocol,{**body,'messages':messages},request_id=request_id)


def settled_tool_contract_failure(status,ledger,db_path):
    calls=ledger.get('calls',[])
    if (status.get('status')!='failed' or status.get('cause')!='TransportError: Invalid or incomplete DeepSeek response'
            or ledger.get('usage_unknown_calls') or not calls or calls[-1]['state']!='invalid_response'
            or sum(c['state']=='invalid_response' for c in calls)!=1
            or any(c['state'] not in ('success','invalid_response') for c in calls)):
        return False
    with sqlite3.connect(Path(db_path).as_uri()+'?mode=ro',uri=True) as db:
        row=db.execute('SELECT request,response,error FROM calls WHERE call_id=?',(calls[-1]['call_id'],)).fetchone()
    if not row or row[2]!='ValueError: Provider returned a tool outside the declared call contract':return False
    request,response=json.loads(row[0]),json.loads(row[1])
    allowed={t['function']['name'] for t in request.get('tools',[])}
    choices=response.get('choices',[])
    return (response.get('model')==MODEL and len(choices)==1 and choices[0].get('finish_reason')=='tool_calls'
            and any(t['function']['name'] not in allowed for t in choices[0]['message'].get('tool_calls',[])))


def validate_split(rows):
    if not isinstance(rows,list) or len(rows)!=3:raise ValueError('Two native training cases and one diagnostic holdout required')
    validate_rows(rows[:2])
    validate_rows([rows[0],rows[2]])
    if len({x['target_commit'] for x in rows})!=3 or len({x['filepath'] for x in rows})!=3:
        raise ValueError('Native training and heldout files/commits overlap')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--repository',type=Path,required=True)
    p.add_argument('--corpus',type=Path,required=True)
    p.add_argument('--task-image',required=True)
    p.add_argument('--meta-image',required=True)
    p.add_argument('--job-id',required=True)
    p.add_argument('--plan-only',action='store_true')
    p.add_argument('--preflight-only',action='store_true')
    p.add_argument('--resume-from')
    p.add_argument('--role-contract-note',action='store_true')
    a=p.parse_args();root=a.root.resolve()
    if root!=Path(DGM_APPROVED_SCOPE_ROOT) or not re.fullmatch('dev-dsflash-sica-fileedit-loop[a-z0-9-]{1,20}',a.job_id):
        raise ValueError('Fixed owner development root and independent loop ID required')
    rows=json.loads(a.corpus.read_text());validate_split(rows)
    source=root/'upstream/sica-sol-meta'
    protocol={'scope':'development_only_native_sica_file_editing_evolution','runs_formal_eval':False,
              'job_id':a.job_id,'model':MODEL,'endpoint':CHAT_URL,'generations':2,
              'task_image':a.task_image,'meta_image':a.meta_image,
              'corpus_sha256':hashlib.sha256(a.corpus.read_bytes()).hexdigest(),
              'splits':{'train':[x['target_commit'] for x in rows[:2]],'diagnostic_heldout':[rows[2]['target_commit']]},
              'task_budget':asdict(TASK_BUDGET),'meta_budget_per_generation':asdict(META_BUDGET),
              'source_files':files_sha(source),
              'adapter_files':{n:hashlib.sha256(Path(__file__).with_name(n).read_bytes()).hexdigest() for n in
                               ('sica_fileedit_evolution.py','sica_fileedit_debug.py','sica_fileedit_entry.py','sica_deepseek_twins.py')},
              'selection':'original select_base_agent mean_score, no heldout selection',
              'scoring':'original FileEditingBenchmark.score_problem in separate reference container',
              'benchmark_cost_field':'compatibility sentinel 10.0, never vendor currency or cost-effect claim',
              'limitations':['native tasks disclose target content; this checks editing and search execution, not vulnerability repair',
                             'three development-exposed public-history tasks, not full twelve-repository reproduction',
                             'one-case execution dataset only; original setup retains public Git history',
                             'heldout outputs unavailable to optimizer, no globally unseen-data claim',
                             'explicit /tmp/task context and bounded pure-Python pytest meta guidance',
                             'original native output limit explicitly mapped to 32768 for development meta calls']}
    checkpoint=None;prior_observations={};resume=None
    if a.role_contract_note:protocol['meta_role_contract_note']=ROLE_NOTE
    runtime_protocol=protocol
    if a.resume_from:
        if (not re.fullmatch('dev-dsflash-sica-fileedit-loop[a-z0-9-]{1,20}',a.resume_from)
                or a.resume_from==a.job_id or not a.role_contract_note):
            raise ValueError('Reviewed G2 tool-contract recovery requires a new identity and explicit role note')
        original=root/'runs'/a.resume_from;previous=original/'evolution'
        old=json.loads((original/'manifest.json').read_text());status=json.loads((original/'status.json').read_text())
        from .deepseek_debug import ledger_status
        ledgers={k:ledger_status(original/'providers'/k) for k in ('task','meta1','meta2')}
        ignored={'job_id','adapter_files','meta_role_contract_note'}
        if ({k:v for k,v in old.items() if k not in ignored}!={k:v for k,v in protocol.items() if k not in ignored}
                or not settled_tool_contract_failure(status,ledgers['meta2'],original/'providers/meta2/deepseek-debug.sqlite3')
                or any(d['usage_unknown_calls'] or any(c['state']!='success' for c in d['calls']) for k,d in ledgers.items() if k!='meta2')
                or any(d['model']!=MODEL or d['endpoint']!=CHAT_URL for d in ledgers.values())):
            raise ValueError('Source is not the reviewed fully received G2 tool-contract failure')
        frozen=json.loads((previous/'meta/2/input.json').read_text())
        parent,_=NativeSelector(source).select(previous/'archive',1)
        review={'inventory':checkpoint_inventory(previous),'next_parent':parent,
                'next_input_sha256':hashlib.sha256(json.dumps(frozen,sort_keys=True).encode()).hexdigest()}
        resume={'source_job':a.resume_from,'review':review,'source_committed_generation':1,
                'reused_source_calls':ledgers['task']['requests']+ledgers['meta1']['requests'],
                'discarded_uncommitted_g2_calls':ledgers['meta2']['requests'],
                'new_meta_role_contract_note':ROLE_NOTE,'new_runtime_adapter_files':protocol['adapter_files'],
                'policy':'reuse only committed G1; restart G2 explicitly; original invalid cash reservation retained'}
        runtime_protocol={**json.loads((previous/'manifest.json').read_text())['protocol'],'committed_resume':resume}
        validate_checkpoint(previous,review,evolution_plan(source,a.meta_image,2,7200,runtime_protocol))
        protocol['committed_resume']=resume;checkpoint=previous,review
        prior_observations=json.loads((original/'training-observations.json').read_text())
    if a.plan_only:print(json.dumps(protocol,indent=2));return
    dest=root/'runs'/a.job_id;dest.mkdir(parents=True,mode=0o700,exist_ok=False)
    write_json(dest/'manifest.json',protocol)
    write_json(dest/'status.json',{'status':'running','phase':'offline_preflight'})
    providers={};scope=None
    try:
        checks=[invoke(source,a.corpus,a.repository,a.task_image,{'mode':'preflight','case_index':i},
                       dest/'preflight'/str(i),isolate_case=True) for i in range(3)]
        if any(not x['base_checkout_matches'] or x['native_no_update_score']!=0 or x['native_oracle_score']!=1 for x in checks):
            raise RuntimeError('Native task calibration failed')
        write_json(dest/'preflight.json',checks)
        if a.preflight_only:
            write_json(dest/'status.json',{'status':'preflight_passed','model_calls':0});return
        scope=CashScope(Path(DGM_APPROVED_SCOPE_ROOT)/DGM_CASH_SCOPE_SUBDIR,DGM_CASH_SCOPE_ID,
                        20_000_000_000,required_imports=[DGM_PRIOR_LEDGER_SHA256])
        identities={k:a.job_id+'-'+k for k in ('task','meta1','meta2')}
        scope.register_jobs(list(identities.values()))
        for key,job in identities.items():
            scope.require_ready(job)
            providers[key]=scope.provider(dest/'providers'/key,job,budget=TASK_BUDGET if key=='task' else META_BUDGET,timeout=180)
        write_json(dest/'cash-binding.json',scope.binding)
        task_provider=providers['task'];observations=prior_observations.copy()

        def episode(agent,index,folder,label):
            # Neither other training rows nor the holdout row enter this bundle.
            write_json(folder/'inputs.json',{'case_index':index,'target_commit':rows[index]['target_commit'],
                                           'agent_files':files_sha(agent),'visible_corpus_cases':1})
            doc=invoke(source,a.corpus,a.repository,a.task_image,{'mode':'run','case_index':index},
                       folder/'invocation',agent=agent,provider=task_provider,call=label,isolate_case=True)
            if doc['answer'] is None or doc['edited_content'] is None or doc['visible_corpus_case_count']!=1:
                raise RuntimeError('Native task submission/export/isolation incomplete')
            grade=invoke(source,a.corpus,a.repository,a.task_image,
                         {'mode':'score','case_index':index,'edited_content':doc['edited_content']},
                         folder/'independent-score',isolate_case=True)
            write_json(folder/'episode.json',{'task':doc['problem_id'],'grade':grade,'duration_seconds':doc['duration_seconds']})
            return doc,grade

        def evaluate(agent,generation,directory):
            results=[];details=[]
            for index in (0,1):
                write_json(dest/'status.json',{'status':'running','phase':'training','generation':generation,'case_index':index})
                before=task_provider.summary()
                doc,grade=episode(agent,index,directory/str(index),f'train-{generation}-{index}')
                after=task_provider.summary()
                results.append({'problem_id':doc['problem_id'],'score':grade['native_score'],
                                'tokens_used':after['reported_input']+after['reported_output']-before['reported_input']-before['reported_output'],
                                'num_cached_tokens':0,'cost_estimate':10.0,'wall_time':doc['duration_seconds'],'timed_out':False,'summary':'observed'})
                details.append(grade)
            observations[str(generation)]=details
            write_json(dest/'training-observations.json',observations)
            return results

        def provider_factory(generation,*_):
            write_json(dest/'status.json',{'status':'running','phase':'native_meta','generation':generation})
            adapter=RoleBoundMetaAdapter if a.role_contract_note else TwinMetaAdapter
            return adapter(providers[f'meta{generation}'],guided=True,override_output_cap=True)

        evolution=evolve(source=source,output=dest/'evolution',image=a.meta_image,provider_factory=provider_factory,
                         evaluate=evaluate,generations=2,timeout=7200,protocol=runtime_protocol,checkpoint=checkpoint)
        for line in evolution['lineage']:
            artifact=json.loads((dest/'evolution/meta'/str(line['generation'])/'result.json').read_text())['document']
            steps,started=successful_steps(artifact)
            if not started or len(steps)!=7 or artifact['answer'] is None:raise RuntimeError('Missing original seven-step submission')
            line['seven_step_names']=steps
        heldout={};selected=evolution['selected']
        for role,generation in (('initial',0),('selected',selected)):
            write_json(dest/'status.json',{'status':'running','phase':'independent_heldout','role':role,'selected':selected})
            code=dest/'evolution/archive'/f'agent_{generation}'/'agent_code'
            with tempfile.TemporaryDirectory(prefix='ftrsi-sica-heldout-') as temp:
                shutil.copytree(code,Path(temp)/'base_agent')
                _,grade=episode(Path(temp),2,dest/'heldout'/role,'heldout-'+role)
            heldout[role]=grade
        ledgers={k:p.summary() for k,p in providers.items()}
        if any(d['usage_unknown_calls'] or any(c['state']!='success' for c in d['calls']) for d in ledgers.values()):
            raise RuntimeError('Nonterminal or failed official receipt')
        write_json(dest/'result.json',{'status':'completed','scope':protocol['scope'],'runs_formal_eval':False,
                                      'evolution':evolution,'training':observations,'heldout':heldout,
                                      'committed_resume':resume,'reused_source_calls':resume['reused_source_calls'] if resume else 0,
                                      'ledgers':ledgers,'cash':scope.summary(),'new_calls':sum(x['requests'] for x in ledgers.values())})
        write_json(dest/'status.json',{'status':'completed','selected':selected})
    except Exception as exc:
        write_json(dest/'status.json',{'status':'failed','error_type':type(exc).__name__,'error':str(exc)[:600],
                                      'cause':type(exc.__cause__).__name__+': '+str(exc.__cause__)[:200] if exc.__cause__ else None,
                                      'ledgers':{k:p.summary() for k,p in providers.items()}})
        raise


if __name__=='__main__':main()
