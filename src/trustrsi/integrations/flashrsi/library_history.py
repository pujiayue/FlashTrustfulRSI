"""Restore a later grader-only stop without repeating previous source or reflection calls."""
from collections import deque
import json
from pathlib import Path
import re

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from . import create_benchmark, native_adapter
from .library_source import LibraryGradingPrefix, read, require, verified_reference
from .runtime.library_replay import verify_conversation


def recorded_config(inputs):
    return dict(type='RunConfig',snapshot_id=inputs['snapshot_id'],
                config=native_adapter.records.config_record(inputs['config']))


def same_record(left,right):
    return json.loads(json.dumps(left,default=dict))==json.loads(json.dumps(right,default=dict))


def verified_syntax_regrade(proofs,source,task,patch,image,witnesses):
    path,regrade=verified_reference(proofs['regrade'])
    witnesses[str(path)]=digest(path)
    require(regrade['scope']=='independent_native_submission_regrade' and regrade['model_calls']==0
            and Path(regrade['source_run']).resolve()==source and regrade['task_id']==task.task_id
            and regrade['task_checksum']==task.metadata['task_checksum'] and regrade['image']==image
            and Path(regrade['model_patch']['path']).resolve()==patch
            and regrade['model_patch']['sha256']==digest(patch),
            'Independent syntax regrade belongs to another source, task, image or patch')
    detail=regrade['result']
    syntax=detail.get('syntax_rejection',{})
    replay=Path(detail['replay_receipt']).resolve()
    check=replay.parent.parent.parent/'verifier/syntax-check.log'
    require(detail['type']=='SWEBenchProVerifier' and detail['official_evaluation_performed'] is True
            and detail['resolved'] is False and detail['patch_apply_exit']==0
            and detail['rewards']['reward']==0
            and detail['rewards']['f2p_observed']==detail['rewards']['p2p_observed']==0
            and syntax.get('validator')=='node --check' and digest(check)==syntax.get('sha256'),
            'Original native zero requires its independent compiler failure witness')
    witnesses.update({str(p):digest(p) for p in (replay,check)})
    return detail


def restore_history(prefix,binding,recipe,image,upstream,old,ancestors):
    """Replay the exact native rollout order and ordered text-worker responses."""
    source=prefix.source
    require(len(ancestors)<=8 and digest(source/'manifest.json')==binding['manifest_sha256']
            and set(old['invocation_prefix'])=={'directory','manifest_sha256','library_grading_prefix'}
            and (old['source']['name'],old['algorithm']['name'],old['harness'])
                ==('swe_bench_pro','gepa','miniagent')
            and old['worker']=={'type':'llm'} and old['model']=='deepseek-flash'
            and old['scope']=='development_only' and old['formal_data_used'] is False
            and old['runs_formal_eval'] is False and old['image']==image and old['upstream_commit']==upstream
            and not old.get('resume_from') and not old.get('first_source_call')
            and read(source/'status.json').get('status')=='failed'
            and read(source/'status.json').get('error')=='Original verifier produced no matching task test observations'
            and not (source/'trust/selection.json').exists()
            and all(old.get(k)==v for k,v in recipe.items() if k!='invocation_prefix'),
            'Expected an unchanged terminal library grading continuation')
    prior_recipe={key:old[key] for key in recipe if key!='invocation_prefix'}
    prior=LibraryGradingPrefix(old['invocation_prefix'],prior_recipe,image,upstream,ancestors=ancestors)
    prefix.witnesses=dict(prior.witnesses)
    prefix.witnesses.update({str(source/name):digest(source/name) for name in ('manifest.json','status.json')})
    require(old['replayed_usage']==dict(prior.usage,accounted_units=prior.spent),
            'Inherited budget differs from its verified source lineage')
    benchmark=create_benchmark(old['source'])
    tasks={task.task_id:task for split,rows in benchmark.load().items() if split in ('train','dev') for task in rows}
    files=sorted((source/'trust/native/trajectories').glob('*.json'))
    archived=[];workers=[]
    for path in files:
        document=read(path)
        prefix.witnesses[str(path)]=digest(path)
        if 'trajectories' in document:
            row,=document['trajectories']
            task=tasks[row['task']['task_id']]
            require(row['task']==native_adapter.records.task_record(task),'Native library task membership changed')
            archived.append((document['snapshot_id'],task,row))
        elif 'trajectory' in document:
            workers.append(document)
    inherited=list(prior.ready)
    require(len(archived)>=len(inherited),'Incomplete inherited source history')
    prefix.ready=deque()
    for (snapshot,task,row),(actual,observed_task,observed) in zip(inherited,archived):
        graded,=benchmark.grade((row,))
        require(snapshot==actual and task==observed_task
                and same_record(native_adapter.records.encode(graded),observed),
                'Inherited native execution differs from its verified parent')
        prefix.ready.append((snapshot,task,graded))
    remaining=archived[len(inherited):]
    operations_path,operations=verified_reference(binding['library_grading_prefix']['operations'])
    prefix.witnesses[str(operations_path)]=digest(operations_path)
    require(operations['scope']=='native_tool_operation_reproduction' and operations['model_calls']==0,
            'Expected independent native file-operation reproduction')
    calls=tuple(settled(source,'chat','https://api.deepseek.com/chat/completions'))
    folders=sorted((source/'invocations').iterdir())
    require([p.name for p in folders]==[f'source-{i:06d}' for i in range(1,len(folders)+1)]
            and len(remaining)==len(folders)-1
            and [r['invocation'] for r in operations['results']]==[p.name for p in folders],
            'Native source executions do not match the graded rollout sequence')
    owned_source_calls=0
    config,=old['environments']
    for i,(folder,proof) in enumerate(zip(folders,operations['results'],strict=True)):
        inputs,result,process=(read(folder/name) for name in ('input.json','result.json','process.json'))
        native=result['document']['native_result']
        paid=[call for call in calls if call[0].startswith(folder.name+'-')]
        verify_conversation(native,paid,folder.name)
        owned_source_calls+=len(paid)
        task=tasks[inputs['environment']['task_id']]
        snapshot_path=source/'trust/native/snapshots'/(inputs['snapshot_id']+'.json')
        native_adapter.snapshots.load_verified(snapshot_path,snapshot_id=inputs['snapshot_id'])
        patch=Path(proof['source_artifact']).resolve()
        require(patch.is_relative_to(source/'environment-swe_bench_pro')
                and digest(patch)==proof['patch_sha256'] and patch.stat().st_size==proof['patch_bytes']
                and proof['task_id']==task.task_id and proof['new_model_calls']==0
                and proof['original_official_calls']==len(paid)
                and result['input_sha256']==signature(inputs) and inputs['editing'] is False
                and inputs['prompt']==task.question and process['returncode']==0
                and process['inference_calls']==len(paid)>0,
                'Library source task, snapshot, calls or reconstructed patch changed')
        prefix.witnesses.update({str(p):digest(p) for p in (patch,snapshot_path,
            *(folder/name for name in ('input.json','result.json','process.json')))})
        if i<len(remaining):
            snapshot,observed_task,record=remaining[i]
            event=record['messages'][-1]
            require(snapshot==inputs['snapshot_id'] and task==observed_task
                    and record['messages'][0]==recorded_config(inputs)
                    and record['messages'][1:-1]==native['messages']
                    and record['status']=='finished' and record['output']==native['answer']
                    and event['task_id']==task.task_id and event['snapshot_id']==snapshot
                    and event['submission_sha256']==digest(patch)
                    and event['image_id']==config['image_ids'][Path(task.env).name],
                    'Graded source trajectory differs from its paid native execution')
            row=native_adapter.records.decode({k:v for k,v in record.items() if k!='task'},task=task)
            graded,=benchmark.grade((row,))
            require(dict(graded.metrics)==record['metrics'],'Native graded source score changed')
        else:
            snapshot=inputs['snapshot_id']
            detail=verified_syntax_regrade(binding['library_grading_prefix'],source,task,patch,
                config['image_ids'][Path(task.env).name],prefix.witnesses)
            event=dict(detail,task_id=task.task_id,task_checksum=task.metadata['task_checksum'],
                snapshot_id=snapshot,image_id=config['image_ids'][Path(task.env).name],
                submission_sha256=digest(patch),submitted_patch_bytes=patch.stat().st_size,
                source_regrade=binding['library_grading_prefix']['regrade'],
                source_operations=binding['library_grading_prefix']['operations'])
            row=native_adapter.records.decode(dict(status='finished',output=native['answer'],
                messages=[recorded_config(inputs),*native['messages'],event],
                usage={'model_calls':native['usage'],'turns':native['turns']}),task=task)
        prefix.ready.append((snapshot,task,row))
    reflections=[call for call in calls if re.fullmatch(r'text-worker-[0-9]{8}',call[0])]
    require(owned_source_calls+len(reflections)==len(calls) and len(reflections)==len(workers),
            'Unmatched source or reflection provider calls')
    prefix.worker_replies=dict(getattr(prior,'worker_replies',{}))
    for call,document in zip(reflections,workers,strict=True):
        name,request,response,*_=call
        choice,=response['choices']
        require(name not in prefix.worker_replies and document['trajectory']['status']=='finished'
                and request['messages'][-1]['content']==document['prompt']
                and choice['message']['content']==document['trajectory']['output'],
                'Reflection prompt or result differs from the native worker execution')
        prefix.worker_replies[name]=(request,response)
    ledger=ledger_status(source/'provider-chat')
    require(len(ledger['calls'])==len(calls) and all(c['state']=='success' for c in ledger['calls']),
            'All continuation requests must be terminal and settled')
    own=dict(requests=len(calls),input_tokens=ledger['accounted_input'],output_tokens=ledger['accounted_output'])
    prefix.usage={key:prior.usage[key]+value for key,value in own.items()}
    prefix.spent=prior.spent+settled_spend(source,len(calls))
    for p in (source/'provider-chat').glob('deepseek-debug.sqlite3*'):
        if p.name.endswith(('.sqlite3','-wal')):prefix.witnesses[str(p)]=digest(p)
    prefix.expected_rollouts=len(prefix.ready)
    prefix.old_events=read(source/'trust/events.json')
    prefix.witnesses[str(source/'trust/events.json')]=digest(source/'trust/events.json')
    prefix.used=[]
