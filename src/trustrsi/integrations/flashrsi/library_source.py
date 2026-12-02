"""Resume source evolution after a grader-only failure, keeping settled executions."""
from collections import deque
from dataclasses import replace
import json
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.provider import write_json
from . import create_benchmark, native_adapter
from .runtime.library_replay import verify_conversation


def read(path):
    return json.loads(path.read_bytes())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verified_reference(reference):
    require(set(reference)=={'path','sha256'},'An immutable evidence reference is required')
    path=Path(reference['path']).resolve()
    require(digest(path)==reference['sha256'],'Library recovery proof changed')
    return path,read(path)


class LibraryGradingPrefix:
    """The first supported profile is GEPA's baseline/train MiniAgent pair.

    This adapter reuses complete actor executions only. It does not repair actor
    code, change scores, supply a candidate, or alter native selection rules.
    Recovery requires an independently reconstructed patch and native regrade.
    """
    miniagent_prefix=None
    legacy_modular_contract=False
    replay_worker_invocations=False

    def __init__(self,binding,recipe,image,upstream,*,ancestors=frozenset()):
        require(set(binding)=={'directory','manifest_sha256','library_grading_prefix'},
                'Select only the sealed library grading recovery')
        proofs=binding['library_grading_prefix']
        require(isinstance(proofs,dict) and set(proofs)=={'operations','regrade'},
                'Both reconstructed operations and native regrade proofs are required')
        self.source=Path(binding['directory']).resolve()
        require(self.source not in ancestors,'Library recovery lineage contains a cycle')
        manifest=self.source/'manifest.json'
        old=read(manifest)
        if old.get('invocation_prefix'):
            from .library_history import restore_history

            restore_history(self,binding,recipe,image,upstream,old,ancestors|{self.source})
            return
        require(digest(manifest)==binding['manifest_sha256']
                and (old['source']['name'],old['algorithm']['name'],old['harness'])
                    ==('swe_bench_pro','gepa','miniagent')
                and old['worker']=={'type':'llm'} and old['model']=='deepseek-flash'
                and old['scope']=='development_only' and old['formal_data_used'] is False
                and old['runs_formal_eval'] is False and old['image']==image
                and old['upstream_commit']==upstream
                and not any(old.get(k) for k in ('invocation_prefix','resume_from','first_source_call'))
                and read(self.source/'status.json').get('status')=='failed'
                and read(self.source/'status.json').get('error')
                    =='Original verifier produced no matching task test observations'
                and not (self.source/'trust/selection.json').exists()
                and all(old.get(k)==v for k,v in recipe.items() if k!='invocation_prefix'),
                'Expected an unchanged terminal GEPA development recipe with a grader-only stop')
        self.witnesses={str(manifest):digest(manifest)}
        operations_path,operations=verified_reference(proofs['operations'])
        regrade_path,regrade=verified_reference(proofs['regrade'])
        self.witnesses.update({str(p):digest(p) for p in (operations_path,regrade_path)})
        require(operations['scope']=='native_tool_operation_reproduction' and operations['model_calls']==0
                and regrade['scope']=='independent_native_submission_regrade' and regrade['model_calls']==0
                and Path(regrade['source_run']).resolve()==self.source,
                'Expected independent zero-call operation and grader proofs')
        benchmark=create_benchmark(old['source'])
        tasks={t.task_id:t for split,rows in benchmark.load().items() if split in ('train','dev') for t in rows}
        initial=native_adapter.snapshots.load_verified(self.source/'trust/initial.json')
        self.witnesses[str(self.source/'trust/initial.json')]=digest(self.source/'trust/initial.json')
        calls=tuple(settled(self.source,'chat','https://api.deepseek.com/chat/completions'))
        folders=sorted((self.source/'invocations').iterdir())
        require([p.name for p in folders]==['source-000001','source-000002']
                and [r['invocation'] for r in operations['results']]==[p.name for p in folders]
                and sum(r['original_official_calls'] for r in operations['results'])==len(calls),
                'Only the two settled source executions may precede this grading stop')
        baseline_path=self.source/'trust/native/trajectories/00001-baseline.json'
        baseline=read(baseline_path)
        baseline_row,=baseline['trajectories']
        self.witnesses[str(baseline_path)]=digest(baseline_path)
        self.ready=deque()
        for i,(folder,proof) in enumerate(zip(folders,operations['results'],strict=True)):
            inputs,result,process=(read(folder/n) for n in ('input.json','result.json','process.json'))
            native=result['document']['native_result']
            paid=[r for r in calls if r[0].startswith(folder.name+'-')]
            verify_conversation(native,paid,folder.name)
            task=tasks[inputs['environment']['task_id']]
            patch=Path(proof['source_artifact']).resolve()
            require(patch.is_relative_to(self.source/'environment-swe_bench_pro')
                    and proof['patch_sha256']==digest(patch) and proof['patch_bytes']==patch.stat().st_size
                    and proof['task_id']==task.task_id and proof['new_model_calls']==0
                    and result['input_sha256']==signature(inputs) and not inputs['editing']
                    and inputs['snapshot_id']==initial.id and inputs['prompt']==task.question
                    and process['returncode']==0 and process['inference_calls']==len(paid)>0,
                    'Library source execution, task, snapshot or reconstructed patch changed')
            self.witnesses.update({str(p):digest(p) for p in (patch,*(folder/n for n in ('input.json','result.json','process.json')))})
            if i==0:
                event=baseline_row['messages'][-1]
                require(baseline['snapshot_id']==initial.id
                        and baseline_row['task']==native_adapter.records.task_record(task)
                        and baseline_row['messages'][1:-1]==native['messages']
                        and baseline_row['output']==native['answer'] and baseline_row['status']=='finished'
                        and event['task_id']==task.task_id and event['snapshot_id']==initial.id
                        and event['submission_sha256']==digest(patch),
                        'Archived library baseline is not the completed actor execution')
                row=native_adapter.records.decode({k:v for k,v in baseline_row.items() if k!='task'},task=task)
                measured,=benchmark.grade((row,))
                require(dict(measured.metrics)==baseline_row['metrics'],'Archived baseline score changed')
                record=baseline_row['messages'][0]
                first_inputs=inputs
            else:
                require(inputs['config']==first_inputs['config'] and regrade['task_id']==task.task_id
                        and regrade['task_checksum']==task.metadata['task_checksum']
                        and regrade['model_patch']['sha256']==digest(patch)
                        and Path(regrade['model_patch']['path']).resolve()==patch,
                        'Regrade is bound to another source task or patch')
                detail=regrade['result']
                gold_path,gold=verified_reference(detail['startup_rejection']['gold_control'])
                self.witnesses[str(gold_path)]=digest(gold_path)
                require(gold['scope']=='judge_only_gold_healthcheck' and gold['model_calls']==0
                        and gold['task_id']==task.task_id and gold['task_checksum']==task.metadata['task_checksum']
                        and gold['image_id']==regrade['image'] and gold['result']['resolved'] is True
                        and gold['result']['rewards']['reward']==1
                        and detail['resolved'] is False and detail['rewards']['reward']==0
                        and detail['rewards']['f2p_observed']==detail['rewards']['p2p_observed']==0,
                        'A healthy same-task gold control must witness the original startup failure')
                event=dict(detail,task_id=task.task_id,task_checksum=task.metadata['task_checksum'],
                    snapshot_id=initial.id,image_id=regrade['image'],submission_sha256=digest(patch),
                    submitted_patch_bytes=patch.stat().st_size,source_regrade=proofs['regrade'],
                    source_operations=proofs['operations'])
                row=native_adapter.records.decode(dict(status='finished',output=native['answer'],
                    messages=[record,*native['messages'],event],
                    usage={'model_calls':native['usage'],'turns':native['turns']}),task=task)
            self.ready.append((initial.id,task,row))
        ledger=ledger_status(self.source/'provider-chat')
        require(all(c['state']=='success' for c in ledger['calls']) and len(ledger['calls'])==len(calls),
                'All original library calls must be settled')
        self.usage=dict(requests=len(calls),input_tokens=ledger['accounted_input'],output_tokens=ledger['accounted_output'])
        self.spent=settled_spend(self.source,len(calls))
        for database in (self.source/'provider-chat').glob('deepseek-debug.sqlite3*'):
            if database.name.endswith(('.sqlite3','-wal')):
                self.witnesses[str(database)]=digest(database)
        self.old_events=read(self.source/'trust/events.json')
        self.witnesses[str(self.source/'trust/events.json')]=digest(self.source/'trust/events.json')
        self.used=[]

    def remaining_budget(self,budget):
        return replace(budget,**{k:getattr(budget,k)-v for k,v in self.usage.items()})

    def worker_transport(self,provider):
        if getattr(self,'worker_replies',None):
            return text_worker_transport(provider,self.worker_replies,frozenset(self.worker_replies))
        return provider

    def bind(self,runtime):
        async def run(agent,task):
            if not self.ready:
                return await runtime(agent,task)
            snapshot,expected,row=self.ready[0]
            require(agent.snapshot.id==snapshot and task==expected,
                    'Native source task or snapshot diverged before the archived prefix ended')
            require(all(digest(Path(p))==h for p,h in self.witnesses.items()),'Library source evidence changed')
            self.ready.popleft()
            self.used.append(task.task_id)
            return row
        return run

    def verify_history(self,directory):
        count=getattr(self,'expected_rollouts',2)
        require(not self.ready and len(self.used)==count and not getattr(self,'worker_replies',None),
                'The original source executions and worker replies were not consumed')
        current=read(directory/'events.json')
        require(current[:len(self.old_events)]==self.old_events,'Native source history diverged')
        write_json(directory/'continued-prefix.json',dict(source=str(self.source),
            reused_source_rollouts=count,original_model_calls=self.usage['requests'],
            new_model_calls_for_reused_rollouts=0,original_events_sha256=digest(self.source/'trust/events.json'),
            witnesses=self.witnesses,scope='grader_only_source_recovery'))
