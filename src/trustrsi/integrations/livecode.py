"""Prepared stdin-code environment shared by unchanged native Agent.run loops."""
import asyncio
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from trustrsi.core.plugins import PluginSpec
from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json


def score_code(code, tests, image, runtime, deps):
    """Run the author's verifier in a disposable, credential-free container."""
    with TemporaryDirectory(prefix='trustrsi-livecode-') as temp:
        root=Path(temp);root.chmod(0o755)
        (root/'request.json').write_text(json.dumps({'code':code,'tests':tests}))
        (root/'request.json').chmod(0o444)
        container='trustrsi-livecode-'+uuid4().hex
        command=['docker','run','--name',container,'--rm','--network','none','--read-only',
            '--user','65534:65534','--cap-drop','ALL','--security-opt','no-new-privileges',
            '--pids-limit','32','--memory','384m','--cpus','1','--tmpfs','/tmp:size=16m',
            '-e','PYTHONPATH=/deps','-e','OPENBLAS_NUM_THREADS=1',
            '-v',f'{root}:/job:ro','-v',f'{runtime}:/verifier:ro','-v',f'{deps}:/deps:ro',
            '--entrypoint','python',image,'-B','/verifier/run.py']
        try:
            result=subprocess.run(command,capture_output=True,text=True,timeout=45,check=True)
        except subprocess.TimeoutExpired:
            # Removing only this UUID-owned container prevents an orphaned test
            # when the Docker client times out. Never touch another run's lease.
            subprocess.run(['docker','rm','-f',container],capture_output=True,timeout=15)
            raise
        receipt=json.loads(result.stdout)
        returned,passed=receipt['grader_returned'],receipt['passed']
        if (receipt['expected']!=len(tests) or type(returned) is not int or type(passed) is not int
                or not 0<=passed<=returned<=len(tests)):
            raise ValueError('Invalid official LiveCodeBench verifier result')
        return receipt


class LiveCodeEnvironment:
    task_environments=('evoagentbench-livecode-subset',)

    def __init__(self,services):
        self.config=dict(services.config)
        self.directory=Path(services.directory)/'environment-livecode'
        self.sequence=0
        self.rows={}

    def prepare(self,tasks):
        from trustrsi.benchmarks.evoagentbench_livecode import GRADER_SHA256
        self.assets=Path(self.config['assets']);self.runtime=self.assets/'verifier'
        self.deps=Path(self.config['deps']);self.image=self.config['image']
        if not re.fullmatch(r'sha256:[0-9a-f]{64}',self.image):
            raise ValueError('LiveCode execution requires an immutable local image')
        manifest=json.loads((self.assets/'manifest.json').read_text())
        if (digest(self.runtime/'testing_util.py')!=GRADER_SHA256 or manifest['grader_sha256']!=GRADER_SHA256
                or digest(self.runtime/'run.py')!=digest(Path(__file__).with_name('livecode_judge.py'))):
            raise ValueError('Pinned LiveCode verifier or wrapper changed')
        if not self.deps.is_dir() or not any(self.deps.iterdir()):
            raise ValueError('Prepared verifier dependencies are missing')
        rows={}
        for split in ('train','test'):
            path=self.assets/(split+'.json')
            if digest(path)!=manifest['sha256'][split]:raise ValueError('LiveCode assets changed')
            for row in json.loads(path.read_text()):
                if row['task_id'] in rows:raise ValueError('Duplicated task across LiveCode roles')
                rows[row['task_id']]=row
        for task in tasks:
            row=rows.get(task.task_id)
            if (row is None or sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()!=task.metadata['task_checksum']
                    or len(row['tests'])!=task.metadata['test_count']):
                raise ValueError('Task does not match the prepared verifier tests')
            self.rows[task.task_id]=row
        subprocess.run(['docker','image','inspect',self.image],check=True,capture_output=True)
        # Import only the grading dependencies, not the verifier or candidate.
        check=subprocess.run(['docker','run','--rm','--network','none','--read-only','--user','65534:65534',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--pids-limit','32','--memory','384m','--cpus','1',
            '-e','PYTHONPATH=/deps','-e','OPENBLAS_NUM_THREADS=1','-v',f'{self.deps}:/deps:ro',
            '--entrypoint','python',self.image,'-B','-c','import numpy'],capture_output=True,text=True,timeout=30)
        if check.returncode:raise ValueError('Prepared verifier dependencies cannot import: '+check.stderr[-1000:])
        self.identity={'image':self.image,'implementation_sha256':digest(Path(__file__)),'verifier_sha256':GRADER_SHA256,
            'wrapper_sha256':digest(self.runtime/'run.py'),'manifest_sha256':digest(self.assets/'manifest.json'),
            'dependencies_sha256':sha256(''.join(str(p.relative_to(self.deps))+digest(p)
                for p in sorted(self.deps.rglob('*')) if p.is_file() and '__pycache__' not in p.parts).encode()).hexdigest()}
        return {'status':'prepared','tasks':sorted(self.rows),'model_calls':0,**self.identity}

    async def run(self,agent,task):
        from trustrsi.benchmarks.evoagentbench_livecode import GRADER_REVISION
        if task.task_id not in self.rows:raise ValueError('Task was not prepared')
        self.sequence+=1;invocation=self.sequence
        result=await agent.run(task.question+'\n\nReturn Python 3 code only, reading standard input and writing the specified output. Use the standard library.')
        if result.status!='finished':raise RuntimeError('Native code-generation trajectory did not finish')
        fenced=re.fullmatch(r'\s*```(?:python)?\s*\n(.*?)\n```\s*',result.output,flags=re.S)
        code=fenced[1] if fenced else result.output
        tests=self.rows[task.task_id]['tests']
        receipt=await asyncio.to_thread(score_code,code,tests,self.image,self.runtime,self.deps)
        event={'type':'LiveCodeBenchVerifier','task_id':task.task_id,'task_checksum':task.metadata['task_checksum'],
               'grader_revision':GRADER_REVISION,'tested':len(tests),'passed':receipt['passed'],
               'code_sha256':sha256(code.encode()).hexdigest(),'runtime':self.identity}
        self.directory.mkdir(parents=True,exist_ok=True)
        write_json(self.directory/f'{invocation:06d}.json',{'snapshot_id':agent.snapshot.id,'code':code,'verifier':receipt,'event':event})
        return replace(result,output=code,messages=(*result.messages,event))


SPEC=PluginSpec('livecode-stdin-runtime','environment',LiveCodeEnvironment,
    ('A03',),('T1',),('S1','S4'),('frozen_task_assets','isolated_code_executor'),
    scope='Prepared official stdin verifier after native Agent.run; no replacement reasoning loop',
    optional_dependencies=('flashrsi',))
