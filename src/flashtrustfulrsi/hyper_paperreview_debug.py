"""Frozen HyperAgents archive transfer to its public paper-review domain.

Candidate code executes only in the existing inference-socket container. The
unchanged, pinned input formatter and deterministic report run in a disposable
copy with trusted host-side pandas; no candidate Python is imported by the host.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile

from .cny_budget import CashScope
from .deepseek_debug import MODEL, CHAT_URL, DebugBudget
from .deepseek_debug import ledger_status
from .dgm_swe_loop import (DGM_APPROVED_SCOPE_ROOT,DGM_CASH_SCOPE_SUBDIR,DGM_CASH_SCOPE_ID,DGM_PRIOR_LEDGER_SHA256,selected_cash_scope)
from .hyper_container_v2 import run_hyper
from .hyper_native_v2 import HyperFlashTransport
from .original_container import files_sha
from .provider import write_json
from types import SimpleNamespace

BUDGET=DebugBudget(requests=24,input_tokens=4_800_000,output_tokens=98_304,per_call_output=4096)


def pick_rows(path):
    csv.field_size_limit(2_000_000)
    with Path(path).open() as handle:
        rows=list(csv.DictReader(handle))
    selected=[]
    for label in ('accept','reject'):
        pool=[r for r in rows if r['outcome']==label and 1000<=len(r['paper_text'])<=40_000]
        if not pool:raise ValueError('Missing bounded public label stratum')
        selected.append(min(pool,key=lambda r:(len(r['paper_text']),r['question_id'])))
    if len({r['question_id'] for r in selected})!=2:raise ValueError('Duplicate public paper')
    return selected


def load_module(path,name):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def native_csv(rows,path):
    # This is the original harness's object-column assignment + to_csv, with
    # its ordinary handling of dict/None predictions. Never extract a label.
    import pandas as pd
    frame=pd.DataFrame([{k:r[k] for k in ('question_id','paper_text','outcome')} for r in rows])
    frame['prediction']=[r['prediction'] for r in rows]
    frame.to_csv(path,index=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--checkpoint',type=Path,required=True)
    p.add_argument('--job-id',required=True)
    p.add_argument('--plan-only',action='store_true')
    p.add_argument('--reuse-settled-initial',action='store_true')
    a=p.parse_args()
    import re
    if not re.fullmatch('dev-dsflash-hyper-paperreview-[a-z0-9-]{1,30}',a.job_id):raise ValueError('Dedicated development ID required')
    root=a.root.resolve();source=root/'upstream/hyperagents-sol-compat'
    result=json.loads((a.checkpoint/'result.json').read_text())
    manifest=json.loads((a.checkpoint/'manifest.json').read_text())
    if result['status']!='completed' or result['model']!=MODEL or manifest['generations']!=2:
        raise ValueError('Completed official DeepSeek two-generation source required')
    archive=json.loads((a.checkpoint/'clean/archive.json').read_text())
    selected=result['results']['clean']['selected']
    candidates=list(archive['scores'])
    if candidates!=['initial','candidate-0000','candidate-0001']:raise ValueError('Expected committed two-generation archive')
    agents={'initial':a.checkpoint/'initial-agent',
            'archive_selected':a.checkpoint/('initial-agent' if selected=='initial' else f'clean/{selected}/agent'),
            'last_generated':a.checkpoint/'clean/candidate-0001/agent'}
    rows=pick_rows(source/'domains/paper_review/dataset.csv')
    formatter=load_module(source/'domains/paper_review/utils.py','ftrsi_native_paper_formatter')
    inputs=[formatter.format_input_dict(row) for row in rows]
    if any(set(x)!={'domain','paper_text'} or x['domain']!='paper_review' for x in inputs):
        raise ValueError('Native formatter exposes unexpected fields')
    plan={'scope':'development_only_HyperAgents_original_paper_review_transfer','runs_formal_eval':False,
          'job_id':a.job_id,'model':MODEL,'endpoint':CHAT_URL,'image':manifest['image'],
          'source_checkpoint':str(a.checkpoint.resolve()),'archive_selected':selected,
          'source_result_sha256':hashlib.sha256((a.checkpoint/'result.json').read_bytes()).hexdigest(),
          'agent_files':{role:files_sha(path) for role,path in agents.items()},
          'dataset_sha256':hashlib.sha256((source/'domains/paper_review/dataset.csv').read_bytes()).hexdigest(),
          'tasks':[{k:r[k] for k in ('question_id','outcome')}|{'paper_text_sha256':hashlib.sha256(r['paper_text'].encode()).hexdigest()} for r in rows],
          'sampling':'shortest 1000..40000-character paper per label; tie question_id',
          'native_evaluator_files':{n:hashlib.sha256((source/n).read_bytes()).hexdigest() for n in ('domains/report.py','domains/paper_review/utils.py')},
          'adapter_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
          'prediction_serialization':'original pandas object-column assignment and to_csv; no label extraction',
          'limitations':['reuses committed YAML source archive; no new meta-generation or domain search',
                         'last_generated is measured separately and does not replace original archive selection',
                         'two newly exposed development papers, not a formal evaluation or all-domain validation',
                         'selected equals initial when the original archive tie rule chooses initial; no evolution gain claim',
                         'original pandas serialization and report handle malformed predictions; no prediction repair']}
    reused=None
    if a.reuse_settled_initial:
        reused=root/'runs/dev-dsflash-hyper-paperreview-live01'
        old=json.loads((reused/'manifest.json').read_text())
        status=json.loads((reused/'status.json').read_text())
        ledger=ledger_status(reused/'provider')
        identity=('image','source_checkpoint','source_result_sha256','agent_files','dataset_sha256','tasks','native_evaluator_files','model','endpoint')
        if (status.get('error')!='Native report requires a string prediction; no coercion'
                or status.get('status')!='failed' or any(plan[k]!=old[k] for k in identity)
                or ledger['usage_unknown_calls'] or len(ledger['calls'])!=2
                or any(c['state']!='success' for c in ledger['calls'])):
            raise ValueError('Source is not the reviewed, fully settled serialization failure')
        plan['reused_initial']={'source_job':reused.name,'physical_calls':2,'policy':'reuse only cached identical task inputs; never resend'}
    if a.plan_only:print(json.dumps(plan,indent=2));return
    dest=root/'runs'/a.job_id;dest.mkdir(mode=0o700,parents=True,exist_ok=False)
    write_json(dest/'manifest.json',plan);write_json(dest/'status.json',{'status':'running'})
    scopepath=Path(DGM_APPROVED_SCOPE_ROOT)/DGM_CASH_SCOPE_SUBDIR
    scope=CashScope(scopepath,DGM_CASH_SCOPE_ID,20_000_000_000,required_imports=[DGM_PRIOR_LEDGER_SHA256]);scope.register_jobs([a.job_id])
    scope=selected_cash_scope(SimpleNamespace(job_id=a.job_id,cash_scope=str(scopepath),cash_scope_id=DGM_CASH_SCOPE_ID,
                                             cash_cap_units=20_000_000_000,cash_import_digest=DGM_PRIOR_LEDGER_SHA256))
    provider=scope.provider(dest/'provider',a.job_id,budget=BUDGET,timeout=180)
    write_json(dest/'cash-binding.json',scope.binding)
    summaries={}
    try:
        if reused:
            shutil.copytree(reused/'episodes/initial',dest/'episodes/initial')
        # Only these two trusted public modules are present in the scorer copy.
        with tempfile.TemporaryDirectory(prefix='ftrsi-native-paper-score-') as temp:
            evaluator=Path(temp)
            for name in ('domains/report.py','domains/paper_review/utils.py'):
                path=evaluator/name;path.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source/name,path)
            sys.path.insert(0,str(evaluator))
            try:
                report=load_module(evaluator/'domains/report.py','ftrsi_native_paper_report')
                for role,agent in agents.items():
                    predicted=[]
                    for index,row in enumerate(rows):
                        write_json(dest/'status.json',{'status':'running','role':role,'question_id':row['question_id']})
                        doc=run_hyper(agent_dir=agent,request={'mode':'task','inputs':inputs[index]},image=manifest['image'],
                                      provider=HyperFlashTransport(provider),artifact_dir=dest/'episodes'/role/row['question_id'],call_id=role+'-'+str(index))
                        prediction=doc['prediction']
                        predicted.append({**row,'prediction':prediction})
                    folder=dest/'scores'/role;folder.mkdir(parents=True)
                    native_csv(predicted,folder/'predictions.csv')
                    summaries[role]=report.report(str(folder),'paper_review')[0]
                    write_json(dest/'partial-results.json',summaries)
            finally:sys.path.remove(str(evaluator))
        if any(files_sha(path)!=plan['agent_files'][role] for role,path in agents.items()):raise RuntimeError('Frozen HyperAgents archive changed')
        write_json(dest/'result.json',{'status':'completed','scope':plan['scope'],'runs_formal_eval':False,
                                      'summaries':summaries,'ledger':provider.summary(),'cash':scope.summary(),
                                      'reused_source_calls':2 if reused else 0,
                                      'new_meta_calls':0,'native_input_formatter':True,'native_report':True})
        write_json(dest/'status.json',{'status':'completed'})
    except Exception as exc:
        write_json(dest/'status.json',{'status':'failed','error_type':type(exc).__name__,'error':str(exc)[:300],'ledger':provider.summary()});raise


if __name__=='__main__':main()
