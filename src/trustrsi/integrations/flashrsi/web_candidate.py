"""Resume native web screening after a verified, zero-inference child-code failure."""
from collections import Counter,deque
from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json
from . import create_benchmark,native_adapter
from .library_source import read,require,verified_reference
from .web_research_receipts import replay_judge,verify_web_episode


class WebCandidateArchive:
    candidate_error=True

    async def prepare(self,source,manifest,reference):
        self.source=source
        proof_path,proof=verified_reference(reference)
        require(proof['scope']=='independent_preinference_candidate_failure' and proof['model_calls']==0
                and Path(proof['original_source']).resolve()==source
                and proof['pipeline_probe']=='completed_failure_observation' and proof['task_status']=='error',
                'Expected an independently observed original candidate code failure')
        benchmark=create_benchmark(manifest['source'])
        tasks={task.task_id:task for split,rows in benchmark.load().items() if split in ('train','dev') for task in rows}
        calls=tuple(settled(source,'chat','https://api.deepseek.com/chat/completions'))
        self.auxiliary=tuple(settled(source,'judge','https://api.deepseek.com/chat/completions'))
        judge,unused=replay_judge(self.auxiliary,manifest['budget']['per_call_output'])
        counts=Counter(name.rsplit('-',1)[0] for name,*_ in calls if name.startswith('source-'))
        folders=sorted((source/'invocations').glob('source-*'))
        traces=[(path,row) for path in sorted((source/'trust/native/trajectories').glob('*.json'))
                for row in read(path).get('trajectories',())]
        require(len(folders)==len(traces)+1 and len(traces)>0,'Expected one ungraded terminal web candidate')
        self.ready=deque();self.counts={};self.proofs=[]
        for index,(folder,archive) in enumerate(zip(folders[:-1],traces,strict=True),1):
            episode,witness=await verify_web_episode(source,benchmark,tasks,judge,index,folder,archive,
                                                     counts.pop(folder.name),miniagent=True)
            self.ready.append(episode);self.proofs.append(witness)
            self.counts[folder.name]=read(folder/'process.json')['inference_calls']
        terminal=folders[-1]
        inputs,process=read(terminal/'input.json'),read(terminal/'process.json')
        task=tasks[proof['task_id']]
        initial=native_adapter.snapshots.load_verified(source/'trust/initial.json')
        candidate=native_adapter.snapshots.load_verified(source/'trust/native/snapshots'/(inputs['snapshot_id']+'.json'))
        row=proof['trajectory'];event=row['messages'][-1]
        require(not unused and not counts and Path(proof['original_invocation']).resolve()==terminal
                and process['returncode']==event['returncode']==1 and process['inference_calls']==0
                and inputs['editing'] is False and inputs['prompt']==task.question
                and inputs['snapshot_id']==proof['candidate_snapshot']==event['snapshot_id']==candidate.id
                and initial.id==proof['initial_snapshot']==event['initial_snapshot_id']
                and inputs['environment']['task_id']==task.task_id
                and row['task']==native_adapter.records.task_record(task) and row['status']=='error'
                and event['type']=='CandidateCodeFailure' and event['inference_calls']==0
                and event['wire_errors']==[] and event['image']==manifest['image']
                and digest_bytes(process['stderr'].encode())==event['stderr_sha256'],
                'Terminal code failure differs from its independently observed original invocation')
        file=event['file']
        require(digest_bytes(initial.files[file].content)==event['previous_sha256']
                and digest_bytes(candidate.files[file].content)==event['candidate_sha256'],
                'Candidate failure refers to different source-file contents')
        trajectory=native_adapter.records.decode({k:v for k,v in row.items() if k!='task'},task=task)
        graded,=benchmark.grade((trajectory,))
        require(dict(graded.metrics)==row['metrics'],'Original native error score did not reproduce')
        self.ready.append((candidate.id,task,trajectory));self.counts[terminal.name]=0
        witnesses=(proof_path,terminal/'input.json',terminal/'process.json',source/'trust/initial.json',
                   source/'trust/native/snapshots'/(candidate.id+'.json'))
        self.failure_witnesses={str(p):digest(p) for p in witnesses}
        for episode in self.proofs:
            self.failure_witnesses.update({str(source/path):checksum for path,checksum in episode['witnesses'].items()})
        for database in source.glob('provider-*/deepseek-debug.sqlite3*'):
            if database.name.endswith(('.sqlite3','-wal')):
                self.failure_witnesses[str(database)]=digest(database)

    def confirm_paid_invocation(self,folder,process,count):
        expected=self.counts.pop(folder.name,None)
        require(expected is not None and count==expected==process['inference_calls']
                and ((count>0 and process['returncode']==0) or (count==0 and process['returncode']!=0)),
                'Native source request counts or failure boundary changed')

    def bind(self,runtime):
        async def run(agent,task):
            if not self.ready:return await runtime(agent,task)
            snapshot,expected,row=self.ready[0]
            require(task==expected and agent.snapshot.id==snapshot,'Native web source order or snapshot diverged')
            require(all(digest(Path(p))==h for p,h in self.failure_witnesses.items()),'Source failure proof changed')
            self.ready.popleft()
            return row
        return run


def digest_bytes(content):
    from hashlib import sha256
    return sha256(content).hexdigest()


class WebCandidatePrefix(InvocationPrefix):
    @classmethod
    async def prepare(cls,binding,recipe,image,upstream):
        source=Path(binding['directory']).resolve();manifest=read(source/'manifest.json')
        require(set(binding)=={'directory','manifest_sha256','web_candidate_prefix'}
                and digest(source/'manifest.json')==binding['manifest_sha256']
                and (manifest['source']['name'],manifest['algorithm']['name'],manifest['harness'])
                    ==('widesearch','darwinx','miniagent'),
                'Unsupported independently witnessed web candidate recovery')
        instance=cls.__new__(cls)
        instance.archive=WebCandidateArchive()
        await instance.archive.prepare(source,manifest,binding['web_candidate_prefix'])
        InvocationPrefix.__init__(instance,binding,recipe,image,upstream,archived_source=instance.archive)
        require(not instance.archive.counts,'Unmatched archived web source invocations')
        return instance

    def worker_transport(self,provider):return provider

    def bind(self,runtime):return self.archive.bind(runtime)

    def verify_history(self,directory):
        require(not self.archive.ready,'Original web source execution was not consumed')
        super().verify_history(directory)
        write_json(directory/'continued-web-candidate.json',dict(source=str(self.source),
            reused_worker_invocations=len(self.used),source_episodes=self.archive.proofs,
            failure_witnesses=self.archive.failure_witnesses,scope='development_only'))
