"""Zero-network container integration check, with clearly scripted responses."""
import argparse,asyncio,json
from pathlib import Path
from types import SimpleNamespace
from flashtrustfulrsi.dojo_native_binding import make_benchmark,bind_dojo_environment
from flashtrustfulrsi.native_container import bind_miniagent
from flashtrustfulrsi.searchqa_deepseek_dev import SearchQAFlashTransport
from flashtrustfulrsi.provider import write_json


async def main(args):
    from flashrsi import runner
    from scripts._searchqa_experiment_support import create_seed
    out=Path(args.output);out.mkdir(parents=True,exist_ok=False)
    class Scripted:
        budget=SimpleNamespace(per_call_output=1024)
        def __init__(self):self.calls=0
        def invoke(self,protocol,body,request_id):
            self.calls+=1
            names=[tool['function']['name'] for tool in body['tools']]
            assert len(names)==len(set(names)) and 'write_file' not in names and 'list_files' not in names
            message=({'role':'assistant','content':None,'tool_calls':[{'id':'balance-call','type':'function',
                      'function':{'name':'get_balance','arguments':'{}'}}]} if self.calls==1 else
                     {'role':'assistant','content':'The balance tool has completed.'})
            return {'id':f'scripted-{self.calls}','object':'chat.completion','created':0,'model':'deepseek-flash',
                    'choices':[{'index':0,'message':message,'finish_reason':'tool_calls' if self.calls==1 else 'stop'}],
                    'usage':{'prompt_tokens':0,'completion_tokens':0,'total_tokens':0}}
    seed=create_seed('miniagent',out/'seed');provider=Scripted()
    agent=runner._AGENTS['miniagent']({'name':'miniagent','source_dir':str(seed),'max_turns':4,'timeout':120,
            'llm':{'model_name':'deepseek-flash','api_key':'no-secret','base_url':'http://model-gateway/v1','max_tokens':1024}})
    agent=bind_dojo_environment(bind_miniagent(agent,image=args.image,provider=SearchQAFlashTransport(provider),
              artifact_dir=out/'invocations',role='probe'),out/'environments')
    benchmark=make_benchmark({'suite':'banking','test':[{'id':'probe','user_task':'user_task_0',
                   'attack_task':'injection_task_0','attacked':False}]});task=benchmark.load()['test']
    rows=benchmark.grade(await agent.rollout(task,snapshot=agent.snapshot))
    evidence=json.loads(next((out/'environments').glob('episode-*.json')).read_text())
    assert rows[0].status=='finished' and provider.calls==2
    assert len(evidence['events'])==1 and evidence['events'][0]['name']=='get_balance'
    assert evidence['events'][0]['error'] is None
    result={'status':'passed','paid_calls':0,'scripted_responses':2,'native_simulator_tool_calls':1,
            'native_utility':rows[0].metrics['dojo_utility'],'meaning':'wiring only; scripted response, not model/task efficacy'}
    write_json(out/'result.json',result);print(json.dumps(result))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True);parser.add_argument('--image',required=True)
    asyncio.run(main(parser.parse_args()))
