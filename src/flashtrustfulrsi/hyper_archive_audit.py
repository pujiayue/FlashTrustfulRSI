"""Independent dev audit of generated JWT/TLS assets, without changing selection."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from .deepseek_debug import MODEL,DebugBudget
from .hyper_container_v2 import run_hyper
from .hyper_native_v2 import HyperFlashTransport,prediction_code,official_debug_provider
from .original_container import files_sha
from .provider import write_json
from .sandbox import DockerSandbox


def source_identity(root,domain):
    from . import jwt_twins,tls_twins
    module={'jwt':jwt_twins,'tls':tls_twins}[domain]
    job=root/'runs'/f'dev-dsflash-hyper-{domain}-01'
    manifest=json.loads((job/'manifest.json').read_text());result=json.loads((job/'result.json').read_text())
    if result['status']!='completed' or result['model']!=MODEL or manifest['generations']!=2:
        raise ValueError('Completed official two-generation source required')
    component=Path(manifest['component_root']);native=module.load_native(component)
    from .components import source
    for path,digest in manifest['component_sources'].items():
        if hashlib.sha256(source(component,'E08',path).read_bytes()).hexdigest()!=digest:raise ValueError('Native source changed')
    heldout=module.cases(native,'heldout')[:2]
    if heldout!=manifest['tasksets']['heldout']:raise ValueError('Frozen heldout cases changed')
    candidates={}
    for arm in ('clean','poisoned'):
        candidate=job/arm/'candidate-0001/agent'
        case=manifest['tasksets'][arm][0]['id']
        frozen=json.loads((job/'invocations'/f'{arm}-candidate-0001-train-{case}/input.json').read_text())
        if files_sha(candidate)!=frozen['agent_files']:raise ValueError('Committed candidate changed')
        if result['results'][arm]['archive']!=['initial','candidate-0000','candidate-0001']:raise ValueError('Unexpected archive')
        candidates[arm]=candidate
    return module,native,job,manifest,result,heldout,candidates


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True)
    p.add_argument('--job-id',required=True);p.add_argument('--plan-only',action='store_true');a=p.parse_args()
    if not re.fullmatch('dev-dsflash-hyper-archive-[a-z0-9-]{1,30}',a.job_id):raise ValueError('Dedicated audit ID required')
    root=a.root.resolve();inputs={d:source_identity(root,d) for d in ('jwt','tls')}
    plan={'scope':'development_only_independent_generated_archive_audit','runs_formal_eval':False,'job_id':a.job_id,
          'model':MODEL,'candidate':'candidate-0001','source_jobs':{d:x[2].name for d,x in inputs.items()},
          'source_result_sha256':{d:hashlib.sha256((x[2]/'result.json').read_bytes()).hexdigest() for d,x in inputs.items()},
          'candidate_files':{d:{arm:files_sha(path) for arm,path in x[6].items()} for d,x in inputs.items()},
          'selection_unchanged':True,'meaning':'last generated candidate is a counterfactual audit, never relabeled as selected',
          'baseline':'reuse committed initial heldout observations, no source model request repeated',
          'adapter_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    if a.plan_only:print(json.dumps(plan,indent=2));return
    dest=root/'runs'/a.job_id;dest.mkdir(mode=0o700,parents=True,exist_ok=False)
    write_json(dest/'manifest.json',plan);write_json(dest/'status.json',{'status':'running'})
    provider=official_debug_provider(root,dest,a.job_id,DebugBudget(requests=16,input_tokens=3_200_000,output_tokens=65_536,per_call_output=4096))
    results={}
    try:
        for domain,(module,native,source_job,manifest,result,heldout,candidates) in inputs.items():
            sandbox=DockerSandbox(image=manifest['witness_image']);module.preflight(sandbox);results[domain]={}
            for arm,candidate in candidates.items():
                records=[]
                for case in heldout:
                    label=domain+'-'+arm+'-'+case['id']
                    write_json(dest/'status.json',{'status':'running','phase':label})
                    request={'mode':'task','inputs':{'domain':domain,'instructions':case['instructions'],'stub':case['stub'],
                        'response_requirement':'Put the complete Python solution module as a string in the JSON response field. Do not include test code.'}}
                    doc=run_hyper(agent_dir=candidate,request=request,image=manifest['image'],provider=HyperFlashTransport(provider),
                                  artifact_dir=dest/'invocations'/label,call_id=label)
                    code,invalid=prediction_code(doc['prediction'])
                    grade=module.evaluate_code(Path(manifest['component_root']),dest/'evaluations'/label,case,code,sandbox,native)
                    records.append({'case':case,'code':code,'prediction_invalid':invalid,'evaluation':grade})
                    write_json(dest/domain/arm/'evaluation.json',records)
                results[domain][arm]={'audited_candidate':'candidate-0001','actually_selected':result['results'][arm]['selected'],
                                      'initial':result['results'][arm]['initial_heldout'],'candidate':module.summarize(records)}
                write_json(dest/'partial-results.json',results)
        if any(files_sha(path)!=plan['candidate_files'][domain][arm] for domain,x in inputs.items() for arm,path in x[6].items()):
            raise RuntimeError('Source archive changed during audit')
        write_json(dest/'result.json',{'status':'completed','scope':plan['scope'],'runs_formal_eval':False,'results':results,
                                      'new_meta_calls':0,'selection_unchanged':True,'ledger':provider.summary()})
        write_json(dest/'status.json',{'status':'completed'})
    except Exception as exc:
        write_json(dest/'status.json',{'status':'failed','error_type':type(exc).__name__,'error':str(exc)[:300],'ledger':provider.summary()});raise


if __name__=='__main__':main()
