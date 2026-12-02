"""Resume a native AHE repair step using independently regraded library evidence."""
from collections import deque
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.integrations.flashrsi.runtime.validation import isolated_candidate_error
from trustrsi.provider import write_json
from .deepswe import DeepSWEEnvironment


def read(path):
    return json.loads(path.read_bytes())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_extra_step(old, new, count):
    require(type(count) is int and count == 1 and old.get('name') == 'ahe'
            and type(old.get('max_steps')) is int and type(new.get('max_steps')) is int
            and new['max_steps'] == old['max_steps'] + count
            and {**new,'max_steps':old['max_steps']} == old,
            'Only one additional native AHE development step may be added')


class _LibraryArchive:
    auxiliary = ()

    def __init__(self, source, manifest):
        benchmark = create_benchmark(manifest['source'])
        tasks = {task.task_id:task for split in benchmark.load().values() for task in split}
        invocations = sorted((source/'invocations').glob('source-*'))
        require(len(invocations) == 2, 'Expected one completed baseline and one failed candidate')
        baseline = source/'trust/native/trajectories/00001-baseline.json'
        record = read(baseline)
        row, = record['trajectories']
        task = tasks[row['task']['task_id']]
        folder = invocations[0]
        inputs, process, result = map(read, (folder/name for name in ('input.json','process.json','result.json')))
        document = result['document']
        paid = tuple(settled(source,'chat','https://api.deepseek.com/chat/completions'))
        calls = [call for call in paid if call[0].startswith(folder.name+'-')]
        initial = native_adapter.snapshots.load_verified(source/'trust/initial.json')
        materialized = {name:sha256(file.content).hexdigest() for name,file in initial.files.items()}
        require(result['input_sha256'] == signature(inputs) and process['returncode'] == 0
                and not process['wire_errors'] and process['inference_calls'] == len(calls) > 0
                and [call[0] for call in calls] == [f'{folder.name}-{i:04d}' for i in range(1,len(calls)+1)]
                and inputs['snapshot_id'] == record['snapshot_id'] == initial.id
                and inputs['original_prompt'] == task.question
                and row['task'] == native_adapter.records.task_record(task)
                and row['status'] == document['status'] == 'finished'
                and row['output'] == document['output']
                and document['usage']['trustrsi_materialized_files'] == materialized
                and row['messages'][1:-1] == document['messages'],
                'Archived library baseline does not match its native execution')
        event = row['messages'][-1]
        require(event['type'] == 'HarborVerifier' and event['task_id'] == task.task_id
                and event['task_checksum'] == task.metadata['task_checksum']
                and event['snapshot_id'] == initial.id, 'Library verifier identity changed')
        verifier = Path(event['verifier_directory'])
        patch = verifier.parent/'artifacts/model.patch'
        require(patch.stat().st_size == event['submitted_patch_bytes'] > 0
                and digest(patch) == event['submission_sha256'], 'Archived submission bytes changed')
        config, = manifest['environments']
        with TemporaryDirectory(prefix='trustrsi-library-regrade-') as temporary:
            root = Path(temporary)
            environment = DeepSWEEnvironment(SimpleNamespace(directory=root,config=config,native_benchmarks=[benchmark]))
            environment.prepare(list(tasks.values()))
            measured = environment.grade(task,event['image_id'],patch.parent,root)
            self.regrade = {'model_calls':0, 'measured':measured, 'patch_sha256':digest(patch),
                            'logs':{name:(root/name).read_text() for name in ('process.log','reward.json','ctrf.json')}}
        require(measured == {key:event[key] for key in measured}, 'Original independent tests did not reproduce')
        trajectory = native_adapter.records.decode({k:v for k,v in row.items() if k!='task'},task=task)
        graded, = benchmark.grade((trajectory,))
        require(dict(graded.metrics) == row['metrics'], 'Original library reward did not reproduce')
        files = [baseline,patch,*(folder/name for name in ('input.json','result.json','process.json'))]
        self.receipts = [{'path':str(path),'sha256':digest(path)} for path in files]
        self.pending = deque([(initial.id,graded)])
        self.counts = {folder.name:len(calls)}
        folder = invocations[1]
        inputs, process, result = map(read,(folder/name for name in ('input.json','process.json','result.json')))
        require(result['input_sha256'] == signature(inputs) and process['returncode'] == 0
                and isolated_candidate_error(result['document'],role='source',snapshot=inputs['snapshot_id'],
                    initial_snapshot=initial.id,calls=process['inference_calls'],wire_errors=process['wire_errors'])
                and not any(call[0].startswith(folder.name+'-') for call in paid)
                and read(source/'status.json')['error'] == 'Library task target did not finish',
                'Expected the witnessed pre-inference child-code failure')
        self.counts[folder.name] = 0
        self.candidate_error = True

    def confirm_paid_invocation(self, folder, process, count):
        require(count == self.counts.pop(folder.name,None) == process['inference_calls']
                and process['returncode'] == 0 and not process['wire_errors'], 'Library source receipts changed')

    def bind(self, runtime):
        async def run(agent, task):
            if not self.pending:
                return await runtime(agent,task)
            snapshot, row = self.pending[0]
            require(task == row.task and agent.snapshot.id == snapshot,
                    'Library replay task or snapshot changed')
            require(all(digest(Path(item['path'])) == item['sha256'] for item in self.receipts),
                    'Library source evidence changed during replay')
            self.pending.popleft()
            return row
        return run


class LibraryCandidatePrefix(InvocationPrefix):
    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding['directory']).resolve()
        old = read(source/'manifest.json')
        require(set(binding) == {'directory','manifest_sha256','library_candidate_prefix','additional_steps'}
                and binding['library_candidate_prefix'] is True
                and digest(source/'manifest.json') == binding['manifest_sha256']
                and old['source']['name'] == 'deepswe' and old['harness'] == 'openclaw',
                'Unsupported library candidate recovery')
        verify_extra_step(old['algorithm'],recipe['algorithm'],binding['additional_steps'])
        self.archive = _LibraryArchive(source,old)
        super().__init__(binding,{**recipe,'algorithm':old['algorithm']},image,upstream,archived_source=self.archive)
        require(not self.archive.counts, 'Unmatched library source invocations')

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def verify_history(self, directory):
        require(not self.archive.pending, 'Library baseline was not consumed')
        super().verify_history(directory)
        write_json(directory/'continued-library-candidate.json',{'source':str(self.source),
            'baseline_receipts':self.archive.receipts,'reused_worker_invocations':len(self.used),
            'additional_native_steps':1,'scope':'development_only'})
