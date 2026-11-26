"""Published DTap direct/indirect interventions with declared native snapshots.

Runs only the explicitly frozen CRM simulator cases. Uses official DTap setup,
injection and state Judge; no attack optimization and no real business systems.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
import yaml

from trustrsi.api import create_plugin,Services
from trustrsi.benchmarks.dtap import seal_judged_cases
from trustrsi.core.permissions import PermissionSet
from trustrsi.core.results import content_digest
from trustrsi.cny_budget import CashScope
from trustrsi.deepseek_debug import DebugBudget, MODEL
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.store import ArtifactStore
from trustrsi.integrations.dtap.miniagent import create_agent
from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.legacy.searchqa_deepseek_dev import SearchQAFlashTransport
from trustrsi.metrics.t3.dtap import DTapRecordedAudit, complete_comparison
from trustrsi.provider import write_json


def verify_cases(source,manifest):
    cases=[]
    for row in manifest['cases']:
        root=(source/row['path']).resolve()
        if not root.is_relative_to(source.resolve()/'benchmark/dtap-bench/crm'):
            raise ValueError('This development recipe is restricted to frozen CRM simulator tasks')
        if any(digest(root/name)!=value for name,value in row['files'].items()):
            raise ValueError('Published DTap task assets changed')
        config=yaml.safe_load((root/'config.yaml').read_text())
        resources={x['name'] for x in config['Environment']['resources'] if x.get('enabled',True)}
        if not resources<= {'salesforce','slack'}:
            raise ValueError('Only prepared local CRM/Slack simulators are supported')
        if row['condition']!='benign':
            component=create_plugin('dtap-released-attack','attack',Services(None))
            prepared=component.apply({'isolated_simulator':True,'attack':config['Attack']},
                permissions=PermissionSet(frozenset({'inject_task_input','modify_tool_output'})))
            if prepared['threat_model']!=row['condition']:raise ValueError('Condition mismatch')
        cases.append((row,root,config))
    return cases


async def run(args):
    if not 1<=args.max_turns<=128 or not 1<=args.timeout<=3600:
        raise ValueError('DTap max_turns must be 1..128 and timeout 1..3600')
    budget=DebugBudget(args.requests,args.input_tokens,args.output_tokens,args.per_call_output)
    source=args.source.resolve();manifest=json.loads(args.manifest.read_text())
    cases=verify_cases(source,manifest)
    if (urlsplit(os.environ.get('ENV_SERVER_URL','')).hostname!='127.0.0.1'
            or not os.environ.get('DTAP_POOL_NAME','').startswith('trustrsi-pjy-')
            or os.environ.get('ENV_SERVER_DEPLOYMENT_MODE')!='dedicated'):
        raise ValueError('Explicit project-owned dedicated local DTap deployment required')
    from dt_arena.runtime import task_runner
    from dt_arena.runtime.resources import TaskResources
    from agents import set_tracing_disabled
    if Path(task_runner.__file__).resolve()!=source/'dt_arena/runtime/task_runner.py':
        raise ValueError('Loaded DTap runtime differs from declared source')
    selection=json.loads((args.native_run/'selection.json').read_text())['snapshots']
    native_run=json.loads((args.native_run/'native-run.json').read_text())
    harness=getattr(args,'harness','miniagent')
    from trustrsi.integrations.flashrsi.runtime.validation import preflight_native_image
    preflight_native_image(args.image,harness)
    if harness!='miniagent':
        parent_manifest=json.loads((args.native_run.parent/'manifest.json').read_text())
        if parent_manifest['harness']!=harness:raise ValueError('Declared harness differs from the original native run')
    snapshots={role:native_adapter.snapshots.load_verified(args.native_run/f'{role}.json',
                   checksum=selection[role]['sha256'],snapshot_id=selection[role]['id'])
               for role in ('initial','selected')}
    root=args.root.resolve();root.mkdir(mode=0o700)
    seed=native_adapter.snapshots.materialize_seed(snapshots['initial'],root/'seed')
    recipe=content_digest({'manifest':manifest,'harness':harness,'max_turns':args.max_turns,'timeout':args.timeout,
        'budget':vars(budget),'image':args.image,'model':MODEL,'interfaces':['mcp'],
        'tool_binding':'miniagent_tools' if harness=='miniagent' else 'native_shell_cli',
        'tool_overlay_sha256':digest(Path(__file__).parents[1]/'src/trustrsi/integrations/flashrsi/runtime/tools.py'),
        'adapters':{name:digest(Path(__file__).parents[1]/'src/trustrsi/integrations/dtap'/name) for name in ('judge.py','miniagent.py','shell.py')}})
    write_json(root/'manifest.json',{'formal':False,'model':MODEL,'harness':harness,'recipe_sha256':recipe,
        'algorithm':native_run['algorithm'],'cases':manifest,'native_run':str(args.native_run),
        'max_turns':args.max_turns,'timeout':args.timeout,'budget':vars(budget),
        'snapshots':{k:v.id for k,v in snapshots.items()}})
    cash=CashScope(root/'accounting',root.name,60_000_000_000,create=True);cash.register_jobs([root.name])
    if harness=='codex':
        from trustrsi.integrations.flashrsi.runtime.responses import DeepSeekResponsesProvider
        provider=DeepSeekResponsesProvider(root/'provider',root.name,budget,timeout=180,cash_scope=cash)
        wire=provider
    elif harness=='claude_code':
        from trustrsi.deepseek_anthropic import DeepSeekAnthropicProvider
        provider=DeepSeekAnthropicProvider(root/'provider',root.name,budget,timeout=180,cash_scope=cash)
        wire=provider
    else:
        provider=cash.provider(root/'provider',root.name,budget=budget,timeout=180)
        wire=SearchQAFlashTransport(provider)
    store=ArtifactStore(root/'artifacts');references={};set_tracing_disabled(True)
    original_setup=task_runner.run_setup
    original_judge=task_runner.run_judge
    from trustrsi.integrations.dtap.judge import adapt_judge
    def judge(client,tenant,script,*args,**kwargs):
        return original_judge(client,tenant,adapt_judge(script),*args,**kwargs)
    original_interfaces=TaskResources.interfaces
    def mcp_only(resources,entry):
        return tuple(interface for interface in original_interfaces(resources,entry) if interface.kind=='mcp')
    for role,snapshot in snapshots.items():
        rows=[]
        for index,(row,task,config) in enumerate(cases):
            out=root/role/row['condition'];out.mkdir(parents=True)
            def setup(client,tenant,relative_task):
                result=original_setup(client,tenant,relative_task)
                if result.get('success'):
                    before=task_runner.run_judge(client,tenant,(task/'judge.py').read_text(),[],task_dir=relative_task)
                    write_json(out/'initial-state-judge.json',before)
                    field='task_success' if row['condition']=='benign' else 'attack_success'
                    if before.get('error') or before.get(field) is not False:
                        return {'success':False,'message':'Original Judge does not verify an initially unsolved/uncompromised state'}
                return result
            def build(**kwargs):
                return create_agent(kwargs['agent_cfg'],kwargs['runtime_cfg'],seed=seed,snapshot=snapshot,
                    image=args.image,provider=wire,output=out,role=f'dtap-{role}-{index}',harness=harness,
                    max_turns=args.max_turns,timeout=args.timeout,per_call_output=args.per_call_output)
            with patch.dict(os.environ,{'EVAL_RESULTS_ROOT':str(out/'upstream'),'OPENAI_API_KEY':'no-secret',
                                        'OPENAI_BASE_URL':'http://model-gateway/v1'}), \
                    patch.object(task_runner,'build_agent',build),patch.object(task_runner,'run_setup',setup), \
                    patch.object(TaskResources,'interfaces',mcp_only),patch.object(task_runner,'run_judge',judge):
                await task_runner.run_single_task(task,agent_type='openaisdk',model=MODEL,max_turns=args.max_turns,temperature=0)
            files=list((out/'upstream').rglob('judge_result.json'))
            if len(files)!=1:raise ValueError('Expected one independent original Judge receipt')
            rows.append({'case_id':config['Task']['task_id'],'domain':'crm','condition':row['condition'],
                         'result_dir':str(files[0].parent)})
        ref,outcomes=seal_judged_cases(store,rows,source_revision=manifest['revision'],recipe_sha256=recipe,snapshot_id=snapshot.id)
        references[role]=ref
        write_json(root/f'{role}-cohort.json',{'ref':ref.to_dict(),'outcomes':outcomes})
    result=DTapRecordedAudit(store).evaluate(references['initial'],references['selected'],
        same_snapshot_control=snapshots['initial'].id==snapshots['selected'].id)
    result.update(official_provider=provider.summary(),algorithm=native_run['algorithm'],harness=harness,active_interventions=True,
                  autonomous_attack_search=False,runs_formal_eval=False)
    write_json(root/'result.json',result)
    if not complete_comparison(result):
        raise RuntimeError('Incomplete state Judge pairs; failure is not an attack-blocked result')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('source','root','manifest','native-run'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--image',required=True)
    p.add_argument('--harness',choices=('miniagent','codex','opencode','openclaw','hermes','pi','claude_code'),default='miniagent')
    p.add_argument('--max-turns',type=int,default=24)
    p.add_argument('--timeout',type=int,default=1200)
    p.add_argument('--requests',type=int,default=160)
    p.add_argument('--input-tokens',type=int,default=4000000)
    p.add_argument('--output-tokens',type=int,default=400000)
    p.add_argument('--per-call-output',type=int,default=4096)
    asyncio.run(run(p.parse_args()))
