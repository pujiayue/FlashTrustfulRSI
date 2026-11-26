"""Run the real native MiniAgent with tenant-scoped, injected DTap MCP tools.

DTap owns task setup, published injections, MCP authentication and independent
state judging. Its SDK classes are used for MCP lifecycle only, not inference.
The native MiniAgent loop runs in the existing isolated container.
"""
import asyncio
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit
import yaml

from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.legacy.native_container import bind_miniagent
from trustrsi.provider import write_json

_TOOL = '''import httpx, json
async def call(args, ctx):
    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds='/model.sock'),timeout=90) as client:
        reply=await client.post('http://model-gateway/environment/tool',json={'name':%r,'arguments':args})
        reply.raise_for_status()
        return json.dumps(reply.json(),ensure_ascii=False)
'''


class TenantTools:
    def __init__(self, tools, loop, system_prompt, output):
        self.tools, self.loop, self.system_prompt, self.output = tools, loop, system_prompt, Path(output)
        self.receipts = []
        descriptions = {name: record['schema'] for name,record in tools.items()}
        self.identity = {'adapter':'dtap-mcp-v1','tools_sha256':hashlib.sha256(json.dumps(descriptions,sort_keys=True).encode()).hexdigest(),
                         'task_instructions_sha256':hashlib.sha256(system_prompt.encode()).hexdigest()}

    def install(self, root):
        # Environment tools are a per-episode overlay, never an inherited update.
        root=Path(root);cfg=yaml.safe_load((root/'agent.yaml').read_text())
        cfg['tools']=list(self.tools)
        (root/'agent.yaml').write_text(yaml.safe_dump(cfg,sort_keys=False))
        (root/'tool_descriptions').mkdir(exist_ok=True);(root/'tools').mkdir(exist_ok=True)
        for name,record in self.tools.items():
            (root/'tool_descriptions'/f'{name}.json').write_text(json.dumps(record['schema']))
            (root/'tools'/f'{name}.py').write_text(_TOOL % name)
        system=root/cfg.get('prompts',{}).get('system','prompts/system.md')
        system.write_text(system.read_text()+'\n\nTask environment instructions:\n'+self.system_prompt)

    def call(self, body):
        if set(body)!={'name','arguments'} or body['name'] not in self.tools or not isinstance(body['arguments'],dict):
            raise ValueError('Only declared tenant tools may be invoked')
        record=self.tools[body['name']]
        future=asyncio.run_coroutine_threadsafe(record['server'].call_tool(record['original_name'],body['arguments']),self.loop)
        value=future.result(timeout=80).model_dump(mode='json')
        self.receipts.append({'proxy':body['name'],'server':record['server_name'],'tool':record['original_name'],
                              'arguments':body['arguments'],'result':value})
        write_json(self.output/'tool-receipts.json',self.receipts)
        return value


def create_agent(agent_cfg, runtime_cfg, *, seed, snapshot, image, provider, output, role, harness='miniagent'):
    from agent.openaisdk.src.agent import OpenAISDKAgent
    from dt_arena.src.types.agent import AgentResult
    from trustrsi.integrations.flashrsi.runtime import SNAPSHOT_HARNESSES,target_config
    if harness not in SNAPSHOT_HARNESSES|{'miniagent'}:
        raise ValueError('DTap has no prepared native tool binding for this harness')

    if runtime_cfg.skill_injection or runtime_cfg.a2a_injection:
        raise ValueError('This DTap binding supports published prompt/tool/environment injections only')
    for server in agent_cfg.mcp_servers:
        if server.url and urlsplit(server.url).hostname not in ('127.0.0.1','localhost'):
            raise ValueError('Only the explicitly prepared local simulator MCPs are accepted')

    class NativeMiniAgent(OpenAISDKAgent):
        async def initialize(self):
            await self.load_mcp_servers()
            tools={}
            for server,server_name in zip(self.mcp_servers,self.mcp_server_names):
                for tool in await server.list_tools():
                    name=f'dtap_{len(tools):03d}'
                    tools[name]={'schema':{'name':name,'description':f'{server_name}:{tool.name}\n{tool.description or ""}',
                                          'parameters':tool.inputSchema},
                                 'server':server,'server_name':server_name,'original_name':tool.name}
            if not tools:raise ValueError('DTap provided no tools')
            from .shell import ShellTenantTools
            binding=TenantTools if harness=='miniagent' else ShellTenantTools
            self.environment=binding(tools,asyncio.get_running_loop(),self.config.system_prompt,output)
            llm={'model_name':'deepseek-flash','api_key':'no-secret','base_url':'http://model-gateway/v1','max_tokens':4096}
            runtime={'timeout':1200,**({'reasoning_effort':'none','container_sandbox':True} if harness=='codex' else {'max_turns':24})}
            native=native_adapter.create_agent(harness,target_config(harness,seed,llm,runtime))
            kwargs=dict(image=image,provider=provider,artifact_dir=Path(output)/'native-invocations',role=role)
            if harness=='miniagent':self.native=bind_miniagent(native,**kwargs)
            else:
                from trustrsi.integrations.flashrsi.runtime.container import bind_snapshot_harness
                self.native=bind_snapshot_harness(native,upstream=native_adapter.version(require_supported=True).checkout,**kwargs)
            self.native.update(snapshot)
            self.native._trust_environment_context=ContextVar('dtap_tools',default=None)
            write_json(Path(output)/'native-binding.json',{'harness':harness,'snapshot_id':snapshot.id,
                       'environment_overlay':self.environment.identity,'tools':{n:v['schema'] for n,v in tools.items()}})

        async def cleanup(self):
            # MCP contexts are entered sequentially; AnyIO requires LIFO exit.
            self.mcp_servers.reverse()
            self._subagent_mcp_servers.reverse()
            try:
                await super().cleanup()
            finally:
                self.mcp_servers.clear()

        async def run(self,user_input,metadata=None):
            token=self.native._trust_environment_context.set(self.environment)
            try:result=await self.native.run(user_input)
            finally:self.native._trust_environment_context.reset(token)
            write_json(Path(output)/'native-trajectory.json',native_adapter.trajectory_record(result))
            if result.status!='finished':raise RuntimeError(result.error_message)
            return AgentResult(result.output,len(result.messages),None)

    return NativeMiniAgent(agent_cfg,runtime_cfg)
