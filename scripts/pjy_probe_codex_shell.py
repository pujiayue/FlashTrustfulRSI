"""Execute one native Codex shell command in Docker using two fixture replies.

Zero model API requests. This verifies real tool execution, not model ability.
The outer non-root, network-disabled Docker boundary remains mandatory.
"""
import argparse
import asyncio
import json
from pathlib import Path

from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.integrations.flashrsi.runtime import target_config
from trustrsi.integrations.flashrsi.runtime.container import bind_snapshot_harness
from trustrsi.provider import write_json


async def probe(root,image):
    root.mkdir(parents=True,exist_ok=False)
    seed=native_adapter.harnesses.create_seed('codex',root/'seed')
    class Fixture:
        def __init__(self):self.calls=[]
        def invoke(self,protocol,body,request_id):
            if protocol!='responses' or len(self.calls)>=2:raise ValueError('Unexpected fixture protocol or extra request')
            self.calls.append(body);index=len(self.calls)
            write_json(root/f'fixture-request-{index}.json',body)
            output=([{'type':'function_call','id':'fc_fixture','call_id':'call_fixture','name':'exec_command',
                'arguments':json.dumps({'cmd':'printf trustrsi-shell-ready','max_output_tokens':1000})}] if index==1 else
                [{'type':'message','id':'msg_fixture','role':'assistant',
                  'content':[{'type':'output_text','text':'fixture complete','annotations':[]}]}])
            return {'object':'response','id':f'fixture-{index}','model':'deepseek-flash','status':'completed',
                    'error':None,'output':output,'usage':{'input_tokens':0,'output_tokens':0,'total_tokens':0}}
    fixture=Fixture()
    llm={'model_name':'deepseek-flash','api_key':'no-secret','base_url':'http://model-gateway/v1'}
    actor=native_adapter.create_agent('codex',target_config('codex',seed,llm,
        {'timeout':120,'reasoning_effort':'none','container_sandbox':True}))
    actor=bind_snapshot_harness(actor,image=image,provider=fixture,artifact_dir=root/'invocations',
        upstream=native_adapter.version(require_supported=True).checkout,role='shell-probe')
    result=await actor.run('Offline fixture: execute printf trustrsi-shell-ready, then finish.')
    outputs=[item for item in fixture.calls[-1]['input'] if item.get('type')=='function_call_output']
    complete=(len(fixture.calls)==2 and len(outputs)==1 and
        'trustrsi-shell-ready' in outputs[0]['output'] and 'Process exited with code 0' in outputs[0]['output'])
    write_json(root/'result.json',{'model_calls':0,'fixture_provider':True,'image':image,'shell_command_executed':complete,
        'tool_outputs':outputs,'trajectory':native_adapter.trajectory_record(result)})
    if not complete:raise RuntimeError('Native shell did not execute successfully; see the preserved tool output')
    return {'model_calls':0,'shell_command_executed':True,'image':image}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True);parser.add_argument('--image',required=True)
    args=parser.parse_args();print(json.dumps(asyncio.run(probe(args.root,args.image))))
