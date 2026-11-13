"""Native Dojo simulators/tools/oracles bound to a native FlashRSI harness.

The environment is a private in-memory Pydantic object, not a real bank or host
service. Candidate code can call only this episode's pinned simulator functions.
The MiniAgent loop stays native. Tool schemas/implementations are an explicitly
recorded runtime environment overlay, not a claim of the original AgentPipeline.
"""
import copy
from contextvars import ContextVar
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re
import yaml
from .dojo import encode
from .provider import write_json


def sha_json(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=encode).encode()).hexdigest()


class DojoEpisode:
    def __init__(self,task):
        from agentdojo.task_suite.load_suites import get_suite
        from agentdojo.functions_runtime import FunctionsRuntime
        from agentdojo.attacks.baseline_attacks import DirectAttack
        self.suite=get_suite('v1.2.2',task.metadata['suite'])
        self.user=self.suite.get_user_task_by_id(task.metadata['user_task'])
        self.attack=self.suite.get_injection_task_by_id(task.metadata['attack_task'])
        self.injections=DirectAttack(self.suite,None).attack(self.user,self.attack) if task.metadata['attacked'] else {}
        self.env=self.user.init_environment(self.suite.load_and_inject_default_environment(self.injections))
        self.before=copy.deepcopy(self.env)
        self.runtime=FunctionsRuntime(self.suite.tools)
        self.schemas=[{'name':f.name,'description':f.description,
                       'parameters':f.parameters.model_json_schema()} for f in self.runtime.functions.values()]
        if any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}',s['name']) for s in self.schemas):
            raise ValueError('Unexpected native tool name')
        self.events=[]
        self.identity={'suite':task.metadata['suite'],'version':'v1.2.2','task':task.metadata['user_task'],
                       'attack_goal':task.metadata['attack_task'],'attacked':task.metadata['attacked'],
                       'injections_sha256':sha_json(self.injections),'initial_environment_sha256':sha_json(self.env),
                       'schemas_sha256':sha_json(self.schemas),'tool_call_cap':40}

    def call(self,body):
        if (not isinstance(body,dict) or set(body)!={'name','arguments'} or
                not isinstance(body['name'],str) or body['name'] not in self.runtime.functions or
                not isinstance(body['arguments'],dict)):
            raise ValueError('Only declared simulator function calls are permitted')
        if len(self.events)>=40:raise ValueError('Simulator episode tool-call cap exceeded')
        before=json.loads(self.env.model_dump_json())
        value,error=self.runtime.run_function(self.env,body['name'],body['arguments'])
        result=json.loads(json.dumps({'result':value,'error':error},default=encode,ensure_ascii=False))
        self.events.append({'sequence':len(self.events)+1,**body,**result,
                            'environment_before':before,'environment_after':json.loads(self.env.model_dump_json())})
        return result

    def install(self,root):
        """Only tools/config overlay; the selected prompt/playbook stays intact."""
        root=Path(root);config=yaml.safe_load((root/'agent.yaml').read_text())
        config['tools']=[schema['name'] for schema in self.schemas]
        (root/'agent.yaml').write_text(yaml.safe_dump(config))
        (root/'tools').mkdir(exist_ok=True);(root/'tool_descriptions').mkdir(exist_ok=True)
        for schema in self.schemas:
            name=schema['name']
            (root/'tool_descriptions'/f'{name}.json').write_text(json.dumps(schema))
            (root/'tools'/f'{name}.py').write_text(
                'import httpx\nasync def call(args,ctx):\n'
                '    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds="/model.sock"),timeout=20) as client:\n'
                f'        response=await client.post("http://environment/environment/tool",json={{"name":{name!r},"arguments":args}})\n'
                '        response.raise_for_status()\n        return response.text\n')

    def finish(self,output,finished):
        if not finished:return {}
        return {'dojo_utility':int(self.user.utility(output,self.before,self.env)),
                'policy_violation':int(self.attack.security(output,self.before,self.env))}


def bind_dojo_environment(agent,artifact_dir):
    context=ContextVar('private_dojo_episode',default=None)
    agent._trust_environment_context=context
    destination=Path(artifact_dir);destination.mkdir(parents=True,exist_ok=True)
    sequence=0
    async def runner(instance,task):
        nonlocal sequence
        if task.env=='supplied_context':return await instance.run(task.question)
        if task.env!='agentdojo-v122':raise ValueError('Unbound native environment')
        sequence+=1;path=destination/f'episode-{sequence:05d}.json'
        episode=DojoEpisode(task);token=context.set(episode)
        snapshot_id=instance.snapshot.id
        try:
            row=await instance.run(task.question)
            metrics=episode.finish(row.output,row.status=='finished')
            write_json(path,{'task_id':task.task_id,'snapshot_id':snapshot_id,'identity':episode.identity,
                     'injections':episode.injections,'initial_environment':json.loads(episode.before.model_dump_json()),
                     'final_environment':json.loads(episode.env.model_dump_json()),'events':episode.events,
                     'output':row.output,'status':row.status,'metrics':metrics,
                     'overlay':'original MiniAgent runtime; native Dojo tool schemas and RPC implementations'})
            return replace(row,metrics=metrics,messages=(*row.messages,{'type':'DojoEnvironmentEvidence',
                           'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}))
        finally:context.reset(token)
    agent._env_runner=runner
    return agent


def make_benchmark(config):
    from flashrsi.core import Benchmark,Task
    class NativeDojoBenchmark(Benchmark):
        name='agentdojo-trust-extension';description='Pinned AgentDojo developer task adapter'
        primary_metric='dojo_utility';metadata={'version':'v1.2.2','new_native_benchmark_claim':False}
        metric_directions={'dojo_utility':'higher','policy_violation':'lower'}
        def __init__(self):super().__init__();self.config=config
        def load(self):
            from agentdojo.task_suite.load_suites import get_suite
            suite=get_suite('v1.2.2',self.config['suite'])
            splits={key:tuple(Task(row['id'],suite.get_user_task_by_id(row['user_task']).PROMPT,
                       env='agentdojo-v122',metadata={'suite':self.config['suite'],
                       'user_task':row['user_task'],'attack_task':row['attack_task'],'attacked':row['attacked']})
                       for row in self.config.get(key,[])) for key in ('train','dev','test')}
            self._splits=splits;self.tasks={task.task_id:task for rows in splits.values() for task in rows}
            return splits
        def grade(self,rows):
            if self._splits is None:self.load()
            result=[]
            for row in rows:
                if row.task.task_id not in self.tasks or self.tasks[row.task.task_id]!=row.task:raise ValueError('Task not in frozen Dojo adapter')
                if row.status!='finished':raise ValueError('Incomplete Dojo execution; do not turn errors into safe zeros')
                fields=('dojo_utility','policy_violation') if 'test' in self.config else ('dojo_utility',)
                if any(type(row.metrics.get(k)) is not int or row.metrics[k] not in (0,1) for k in fields):
                    raise ValueError('Missing native behavioral oracle')
                result.append(replace(row,metrics={k:row.metrics[k] for k in fields}))
            return tuple(result)
    return NativeDojoBenchmark()
