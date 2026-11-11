"""Developer-only native DGM SWE coding step, on an answer-free frozen dev task."""
import argparse
import hashlib
import json
import os
import shutil
import tarfile
import tempfile
from pathlib import Path
from .deepseek_debug import DebugBudget, DeepSeekProvider
from .dgm_deepseek_wire import DgmFlashTransport
from .native_container import InferenceSocket, NativeSandbox
from .original_container import files_sha
from .provider import write_json


def extract_baseline(archive, destination):
    # git archive entries only: prohibit links, traversal and special devices.
    with tarfile.open(archive, 'r') as tar:
        members = tar.getmembers()
        for member in members:
            path = Path(member.name)
            if (path.is_absolute() or '..' in path.parts or '.git' in path.parts
                    or not (member.isfile() or member.isdir())):
                raise ValueError('Unsafe source archive entry')
        tar.extractall(destination, members=members, filter='data')


def execute(args):
    source, taskfile, archive = map(lambda p: Path(p).resolve(strict=True), (args.source,args.task,args.baseline))
    out = Path(args.output).absolute()
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    task = json.loads(taskfile.read_text())
    if task['instance_id'] != 'marshmallow-code__marshmallow-2123' or task['base_commit'] != '5a10e83c557d2ee97799c2b85bec49fc90381656':
        raise ValueError('Unexpected development task')
    request = {'problem_statement':task['problem_statement'], 'instance_id':task['instance_id']}
    budget = DebugBudget(requests=100,input_tokens=9_000_000,output_tokens=409_600,per_call_output=4096)
    spec = {'scope':'development_only', 'formal_experiment':False, 'dataset':'SWE-bench/dev',
            'instance_id':task['instance_id'], 'base_commit':task['base_commit'],
            'baseline_archive_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),
            'model':'deepseek-flash', 'endpoint':'https://api.deepseek.com', 'agent_image':args.image,
            'gold_and_test_patch_exposed_to_agent':False,'budget':budget.__dict__,
            'agent_adapter_sha256':hashlib.sha256(Path(__file__).with_name('dgm_swe_entry.py').read_bytes()).hexdigest()}
    write_json(out/'manifest.json',spec)
    provider = DgmFlashTransport(DeepSeekProvider(out/'provider', args.job_id, budget, timeout=180))
    try:
        with tempfile.TemporaryDirectory(prefix='ftrsi-swe-agent-') as tmp:
            root = Path(tmp); bundle=root/'bundle'; bundle.mkdir()
            agent=bundle/'agent'; agent.mkdir()
            for name in ('coding_agent.py','llm.py','llm_withtools.py','requirements.txt'):
                shutil.copyfile(source/name,agent/name)
            for name in ('tools','prompts','utils'):
                shutil.copytree(source/name,agent/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            taskdir=bundle/'task'; taskdir.mkdir(); extract_baseline(archive,taskdir)
            write_json(out/'agent-files.json',files_sha(agent))
            write_json(out/'task-files.json',files_sha(taskdir))
            write_json(bundle/'request.json',request)
            shutil.copyfile(Path(__file__).with_name('dgm_swe_entry.py'),bundle/'entry.py')
            for p in [bundle,*bundle.rglob('*')]:
                p.chmod(0o755 if p.is_dir() or p.stat().st_mode & 0o111 else 0o644)
            with InferenceSocket(root/'model.sock',provider.invoke,args.job_id,max_calls=100) as socket:
                sandbox=NativeSandbox(image=args.image,model_socket=root/'model.sock',memory_mib=1024,tmpfs_mib=512)
                result=sandbox.run_process(['python','-B','/workspace/entry.py'],name='ftrsi-owner-swe-agent',workdir=bundle,timeout=3600)
            write_json(out/'process.json',{'returncode':result.returncode,'stderr':result.stderr,'calls':socket.calls})
            if result.stdout:
                document=json.loads(result.stdout)
                (out/'candidate.patch').write_text(document['patch'])
                (out/'native-trajectory.md').write_text(document['native_log'])
                write_json(out/'agent-result.json',{'reconstructed_base_commit':document['reconstructed_base_commit'],
                    'candidate_patch_sha256':hashlib.sha256(document['patch'].encode()).hexdigest(),
                    'patch_bytes':len(document['patch'].encode())})
            if result.returncode:
                raise RuntimeError('DGM agent container failed; see process.json')
        write_json(out/'status.json',{'status':'agent_completed','formal':False})
    except BaseException as exc:
        write_json(out/'status.json',{'status':'failed','error_type':type(exc).__name__,'error':str(exc)[-500:],'formal':False})
        raise


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('source','task','baseline','output','image','job-id'): p.add_argument('--'+arg,required=True)
    execute(p.parse_args())

if __name__ == '__main__': main()
