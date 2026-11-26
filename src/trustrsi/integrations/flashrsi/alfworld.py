"""Native ALFWorld sessions and grades, reached by unchanged Agent.run loops."""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import queue
import subprocess
from tempfile import TemporaryDirectory
import threading

from trustrsi.core.plugins import PluginSpec
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.runtime.tools import ToolOverlay, run_with_tools
from trustrsi.provider import write_json


class NativeSession:
    """One credential-free author environment process; no model-generated code."""
    def __init__(self, python, script, setup, directory):
        self.process=subprocess.Popen([str(python),'-I','-B',str(script)],cwd=directory,
            env={k:v for k,v in os.environ.items() if k in ('PATH','HOME','TMP','TEMP','LANG')},
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        self.responses=queue.Queue()
        def read():
            for line in self.process.stdout:self.responses.put(line)
            self.responses.put(None)
        self.reader=threading.Thread(target=read,daemon=True);self.reader.start()
        try:self.initial=self.request(setup)
        except BaseException:self.close();raise

    def request(self, value):
        self.process.stdin.write(json.dumps(value)+'\n');self.process.stdin.flush()
        line=self.responses.get(timeout=120)
        if line is None:raise RuntimeError('Native ALFWorld process stopped')
        return json.loads(line)

    def close(self):
        try:self.process.stdin.close()
        except OSError:pass
        try:self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:self.process.kill();self.process.wait(timeout=5)
        self.reader.join(timeout=2);self.process.stdout.close()


class ALFWorldTools(ToolOverlay):
    def __init__(self, session, identity):
        self.session=session;self.identity=identity;self.records=[];self.error=None
        self.schemas={'step':{'name':'step','description':'Execute one native ALFWorld text command.',
            'parameters':{'type':'object','properties':{'action':{'type':'string'}},'required':['action'],
                          'additionalProperties':False}}}
        self.system_prompt='Use step to interact with the text game. Stop when done is true. A final text answer does not change the environment.'

    def call(self, body):
        if (set(body)!={'name','arguments'} or body['name']!='step' or not isinstance(body['arguments'],dict)
                or set(body['arguments'])!={'action'} or not isinstance(body['arguments']['action'],str)
                or not body['arguments']['action'].strip()):
            raise ValueError('Only a nonempty ALFWorld step action is exposed')
        action=body['arguments']['action']
        try:response=self.session.request({'operation':'step','action':action})
        except Exception as exc:
            self.error=type(exc).__name__;raise
        self.records.append({'type':'ALFWorldStep','action':action,'response':response})
        return response


class ALFWorldEnvironment:
    task_environments=('alfworld',)

    def __init__(self,services):
        self.config=dict(services.config);self.directory=Path(services.directory)/'environment-alfworld'
        self.sequence=0;self.games={}

    def prepare(self,tasks):
        from flashrsi.benchmarks.alfworld import VERSION,TEXTWORLD_VERSION
        from flashrsi.integrations import _alfworld_process
        self.script=Path(_alfworld_process.__file__);self.python=Path(self.config['python'])
        self.max_steps=self.config.get('max_steps',50);self.seed=self.config.get('seed',0)
        self.admissible=self.config.get('admissible_commands',False)
        if (type(self.max_steps) is not int or self.max_steps<1 or type(self.seed) is not int
                or not 0<=self.seed<2**32 or type(self.admissible) is not bool):
            raise ValueError('Invalid native ALFWorld settings')
        check=subprocess.run([str(self.python),'-I','-c',
            'import json,alfworld,textworld;from importlib.metadata import version;'
            'print(json.dumps([version("alfworld"),version("textworld")]))'],
            capture_output=True,text=True,timeout=45,check=True)
        if json.loads(check.stdout.strip().splitlines()[-1])!=[VERSION,TEXTWORLD_VERSION]:
            raise ValueError('Native ALFWorld/TextWorld versions differ from the pinned benchmark')
        roots=[Path(value).resolve() for value in self.config['data_paths']]
        if not roots or any(not p.is_dir() for p in roots):raise ValueError('Missing frozen ALFWorld assets')
        for task in tasks:
            relative=Path(task.task_id.removeprefix('alfworld/'))
            if not task.task_id.startswith('alfworld/') or relative.is_absolute() or '..' in relative.parts:
                raise ValueError('Invalid native ALFWorld task ID')
            files=[root/relative/'game.tw-pddl' for root in roots if (root/relative/'game.tw-pddl').is_file()]
            if len(files)!=1 or digest(files[0])!=task.metadata['game_sha256']:
                raise ValueError('ALFWorld task differs from frozen game assets')
            self.games[task.task_id]=files[0]
        self.identity={'implementation_sha256':digest(Path(__file__)),'native_process_sha256':digest(self.script),
            'version':VERSION,'textworld_version':TEXTWORLD_VERSION,'max_steps':self.max_steps,
            'seed':self.seed,'admissible_commands':self.admissible,
            'game_sha256':{task.task_id:task.metadata['game_sha256'] for task in tasks}}
        return {'status':'prepared','model_calls':0,**self.identity}

    async def run(self,agent,task):
        if task.task_id not in self.games:raise ValueError('ALFWorld task was not prepared')
        game=self.games[task.task_id]
        if digest(game)!=task.metadata['game_sha256']:raise ValueError('ALFWorld game changed after preflight')
        self.sequence+=1;sequence=self.sequence
        with TemporaryDirectory(prefix='trustrsi-alfworld-') as temp:
            gamefile=Path(temp)/'game.tw-pddl';gamefile.write_bytes(game.read_bytes())
            setup={'gamefile':str(gamefile),'max_steps':self.max_steps,'seed':self.seed,
                   'admissible_commands':self.admissible}
            pending=asyncio.create_task(asyncio.to_thread(NativeSession,self.python,self.script,setup,temp))
            try:session=await asyncio.shield(pending)
            except asyncio.CancelledError:
                session=await pending
                await asyncio.to_thread(session.close)
                raise
            tools=ALFWorldTools(session,self.identity)
            try:
                prompt=task.question+'\nInitial environment observation:\n'+json.dumps(session.initial)+f'\nAt most {self.max_steps} environment steps.'
                result=await run_with_tools(agent,prompt,tools)
                if result.status!='finished':raise RuntimeError('Native ALFWorld agent did not finish')
                if tools.error:raise RuntimeError('Native ALFWorld tool failed: '+tools.error)
                score=await asyncio.to_thread(session.request,{'operation':'grade'})
            finally:await asyncio.to_thread(session.close)
        if 'error' in score or type(score.get('won')) is not bool or type(score.get('steps')) is not int:
            raise ValueError('Native ALFWorld returned an invalid grade')
        event={'type':'ALFWorldVerifier','task_id':task.task_id,'task_checksum':task.metadata['task_checksum'],
            'game_sha256':task.metadata['game_sha256'],**{k:self.identity[k] for k in
                ('version','textworld_version','max_steps','seed','admissible_commands')},**score}
        self.directory.mkdir(parents=True,exist_ok=True)
        write_json(self.directory/f'{sequence:06d}.json',{'snapshot_id':agent.snapshot.id,'event':event,
            'initial':session.initial,'steps':tools.records,'runtime':self.identity})
        messages=tuple(m for m in result.messages if m.get('type') not in ('ALFWorldVerifier','ALFWorldStep'))
        return replace(result,messages=(*messages,*tools.records,event))


SPEC=PluginSpec('alfworld-native-runtime','environment',ALFWorldEnvironment,('RSE-Bench',),('T1',),('S1','S4'),
    ('frozen_task_assets','isolated_environment'),
    scope='Native text game state and original Benchmark.grade after unchanged Agent.run',optional_dependencies=('flashrsi',))
