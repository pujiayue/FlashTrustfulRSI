"""Per-episode tools for native harnesses; never persisted in candidate snapshots."""
from contextvars import ContextVar
from pathlib import Path
import json
import yaml

_TOOL = '''import httpx, json
async def call(args, ctx):
    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds='/model.sock'),timeout=90) as client:
        reply=await client.post('http://model-gateway/environment/tool',json={'name':%r,'arguments':args})
        reply.raise_for_status()
        return json.dumps(reply.json(),ensure_ascii=False)
'''

_CLIENT='''import http.client,json,socket,sys
from pathlib import Path
catalog=json.loads(Path(__file__).with_name('catalog.json').read_text())
if sys.argv[1:]==['--list']:
    print(json.dumps({name:item['description'] for name,item in catalog.items()}));sys.exit(0)
if len(sys.argv)==3 and sys.argv[1]=='--describe':
    print(json.dumps(catalog[sys.argv[2]]));sys.exit(0)
if len(sys.argv)!=3 or sys.argv[1] not in catalog:
    raise SystemExit("Use --list, --describe NAME, or NAME 'JSON_OBJECT'")
args=json.loads(sys.argv[2])
if not isinstance(args,dict):raise ValueError('Tool arguments must be an object')
class LocalSocket(http.client.HTTPConnection):
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout);self.sock.connect('/model.sock')
wire=LocalSocket('local',timeout=90)
try:
    wire.request('POST','/environment/tool',json.dumps({'name':sys.argv[1],'arguments':args}),{'Content-Type':'application/json'})
    reply=wire.getresponse();body=reply.read()
    if reply.status!=200:raise RuntimeError('Tenant tool failed: '+body.decode()[:1000])
    print(body.decode())
finally:wire.close()
'''

class ToolOverlay:
    """Subclasses provide schemas, system_prompt, identity and call(body)."""

    def install(self, root):
        # Environment tools are a per-episode overlay, never an inherited update.
        root=Path(root);cfg=yaml.safe_load((root/'agent.yaml').read_text())
        cfg['tools']=list(self.schemas)
        (root/'agent.yaml').write_text(yaml.safe_dump(cfg,sort_keys=False))
        (root/'tool_descriptions').mkdir(exist_ok=True);(root/'tools').mkdir(exist_ok=True)
        for name,schema in self.schemas.items():
            (root/'tool_descriptions'/f'{name}.json').write_text(json.dumps(schema))
            (root/'tools'/f'{name}.py').write_text(_TOOL % name)
        system=root/cfg.get('prompts',{}).get('system','prompts/system.md')
        system.write_text(system.read_text()+'\n\nTask environment instructions:\n'+self.system_prompt)

    def install_bundle(self,root):
        root=Path(root);root.mkdir(exist_ok=False)
        (root/'catalog.json').write_text(json.dumps(self.schemas))
        (root/'tool.py').write_text(_CLIENT)

    def task_prompt(self,prompt):
        return (self.system_prompt+'\n\nTask environment tools are available through your native shell/terminal tool. '
            'Use `python /workspace/environment/tool.py --list` to list them, '
            '`python /workspace/environment/tool.py --describe NAME` for the exact argument schema, '
            'then `python /workspace/environment/tool.py NAME \'JSON_OBJECT\'` to execute. '
            'NAME must be the catalog key returned by --list, not a display name from its description. '
            'These commands reach only this task\'s declared isolated environment. '
            'Do not install clients, invent endpoints or search for credentials. '
            'Perform the task through the supplied tools; an answer claiming completion is not an environment action.'
            '\n\nUser task:\n'+prompt)


async def run_with_tools(agent, prompt, tools):
    """Call the original native loop with one task-local tool context."""
    if not hasattr(agent, '_trust_environment_context'):
        agent._trust_environment_context=ContextVar('task_tools', default=None)
    token=agent._trust_environment_context.set(tools)
    try:return await agent.run(prompt)
    finally:agent._trust_environment_context.reset(token)
