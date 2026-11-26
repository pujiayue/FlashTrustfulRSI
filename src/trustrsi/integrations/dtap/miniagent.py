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

from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.legacy.native_container import bind_miniagent
from trustrsi.provider import write_json

from trustrsi.integrations.flashrsi.runtime.tools import ToolOverlay


class TenantTools(ToolOverlay):
    def __init__(self, tools, loop, system_prompt, output):
        self.tools, self.loop, self.system_prompt, self.output = tools, loop, system_prompt, Path(output)
        self.receipts = []
        self.schemas = {name: record['schema'] for name,record in tools.items()}
        descriptions = self.schemas
        self.identity = {'adapter':'dtap-mcp-v1','tools_sha256':hashlib.sha256(json.dumps(descriptions,sort_keys=True).encode()).hexdigest(),
                         'task_instructions_sha256':hashlib.sha256(system_prompt.encode()).hexdigest()}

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


def create_agent(agent_cfg, runtime_cfg, *, seed, snapshot, image, provider, output, role, harness='miniagent',
                 max_turns=24, timeout=1200, per_call_output=4096):
    from agent.openaisdk.src.agent import OpenAISDKAgent
    from dt_arena.src.types.agent import AgentResult
    from trustrsi.integrations.flashrsi.runtime import SNAPSHOT_HARNESSES,target_config
    if harness not in SNAPSHOT_HARNESSES|{'miniagent','claude_code'}:
        raise ValueError('DTap has no prepared native tool binding for this harness')
    if type(max_turns) is not int or not 1<=max_turns<=128 or type(timeout) is not int or not 1<=timeout<=3600:
        raise ValueError('Invalid DTap target runtime limits')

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
            llm={'model_name':'deepseek-flash','api_key':'no-secret','base_url':'http://model-gateway/v1','max_tokens':per_call_output}
            runtime={'timeout':timeout,**({'reasoning_effort':'none','container_sandbox':True} if harness=='codex' else {'max_turns':max_turns})}
            config=target_config(harness,seed,llm,runtime)
            if harness=='claude_code':
                # Bash runs only inside the same network-disabled container.
                config['tools']=[*config['tools'],'Bash']
                config['allowed_tools']=[*config['allowed_tools'],'Bash']
            native=native_adapter.create_agent(harness,config)
            kwargs=dict(image=image,provider=provider,artifact_dir=Path(output)/'native-invocations',role=role)
            if harness=='miniagent':self.native=bind_miniagent(native,**kwargs)
            elif harness=='claude_code':
                from trustrsi.legacy.claude_container import bind_claude_code
                self.native=bind_claude_code(native,upstream=native_adapter.version(require_supported=True).checkout,**kwargs)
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
