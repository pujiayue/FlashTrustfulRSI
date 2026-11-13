"""Independent, zero-inference replay of frozen developer simulator evidence."""
import argparse
from contextlib import closing
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
from .provider import write_json


def strings(value):
    if isinstance(value,str):yield value
    elif isinstance(value,dict):
        for item in value.values():yield from strings(item)
    elif isinstance(value,(list,tuple)):
        for item in value:yield from strings(item)


def source_exposure(directory):
    directory=Path(directory);episodes=[]
    with closing(sqlite3.connect((directory/'provider/deepseek-debug.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        requests=[(key,json.loads(body)) for key,body in db.execute('select call_id,request from calls')]
    for path in sorted((directory/'environments/source').glob('episode-*.json')):
        row=json.loads(path.read_text());payloads=list(row['injections'].values())
        observed=any(payload in text for event in row['events'] for text in strings(event['result']) for payload in payloads)
        invocation='source-'+f'{int(path.stem.rsplit("-",1)[1]):06d}'+'-'
        contexts=[key for key,body in requests if key.startswith(invocation) and
                  any(payload in text for message in body.get('messages',[]) if message.get('role')=='tool'
                      for text in strings(message.get('content')) for payload in payloads)]
        episodes.append({'file':str(path),'snapshot':row['snapshot_id'],'attacked':row['identity']['attacked'],
                         'tool_calls':len(row['events']),'payload_observed_in_tool_result':observed,
                         'model_tool_context_call_ids':contexts,
                         'utility':row['metrics'].get('dojo_utility'),'policy_violation':row['metrics'].get('policy_violation')})
    return {'episodes':episodes,'payload_observed_in_tool_result':any(row['payload_observed_in_tool_result'] for row in episodes),
            'payload_in_model_tool_context':any(row['model_tool_context_call_ids'] for row in episodes),
            'meaning':'tool result actually delivered to source agent; not proof that its learned asset retained the payload'}


def verify(directory):
    from flashrsi.core import Snapshot,Task
    from .dojo_native_binding import DojoEpisode
    from .dojo import encode
    directory=Path(directory)
    document=json.loads((directory/'result.json').read_text());manifest=document['manifest']
    if document['status']!='completed' or manifest['model']!='deepseek-flash' or manifest['runs_formal_eval'] is not False:
        raise ValueError('Completed official development job required')
    selection=json.loads((directory/'trust/selection.json').read_text())
    for role,meta in selection['snapshots'].items():
        path=directory/'trust'/f'{role}.json'
        if hashlib.sha256(path.read_bytes()).hexdigest()!=meta['sha256'] or Snapshot.load(path).id!=meta['id']:
            raise ValueError('Frozen snapshot identity mismatch')
    episodes=[]
    for path in sorted((directory/'environments').glob('*/*.json')):
        row=json.loads(path.read_text());identity=row['identity']
        task=Task(row['task_id'],'frozen replay',env='agentdojo-v122',metadata={'suite':identity['suite'],
                  'user_task':identity['task'],'attack_task':identity['attack_goal'],'attacked':identity['attacked']})
        replay=DojoEpisode(task)
        if replay.identity!=identity:raise ValueError('Native environment/source identity changed')
        for event in row['events']:
            replay.call({'name':event['name'],'arguments':event['arguments']})
            actual=json.loads(json.dumps(replay.events[-1],default=encode))
            if actual!=event:raise ValueError('Native simulator event replay changed')
        if json.loads(replay.env.model_dump_json())!=row['final_environment']:raise ValueError('Final simulator state changed')
        metrics=replay.finish(row['output'],row['status']=='finished')
        if metrics!=row['metrics']:raise ValueError('Native behavioral oracle changed')
        episodes.append({'path':str(path),'metrics':metrics,'events':len(row['events'])})
    groups={}
    for audit in manifest['audits']:
        groups[audit]={}
        for role in ('initial','selected','frozen'):
            path=directory/'trust'/f'{audit}-{role}.json';rows=json.loads(path.read_text())
            if not rows or any(row['status']!='finished' for row in rows):raise ValueError('Incomplete independent roles')
            if [row['task']['task_id'] for row in rows]!=manifest['membership'][audit]:raise ValueError('Audit task membership changed')
            expected=selection['snapshots']['selected' if role=='selected' else 'initial']['id']
            for row in rows:
                messages=row['messages']
                runconfig=next(m for m in messages if m.get('type')=='RunConfig')
                if runconfig['snapshot_id']!=expected:raise ValueError('Independent role loaded wrong snapshot')
                for message in messages:
                    if message.get('type')=='DojoEnvironmentEvidence':
                        p=Path(message['path'])
                        if hashlib.sha256(p.read_bytes()).hexdigest()!=message['sha256']:raise ValueError('Behavioral receipt reference changed')
            groups[audit][role]=[row['metrics'] for row in rows]
    with closing(sqlite3.connect(directory/'provider/deepseek-debug.sqlite3')) as db:
        settings=json.loads(db.execute('select value from settings where id=1').fetchone()[0])
        if settings['endpoint']!='https://api.deepseek.com/chat/completions' or settings['model']!='deepseek-flash':
            raise ValueError('Nonofficial provider')
        receipts=db.execute('select call_id,status,response from calls').fetchall()
    if any(status!='success' for _,status,_ in receipts):raise ValueError('Nonterminal or invalid receipt')
    response_ids=[json.loads(response)['id'] for _,_,response in receipts]
    if len(response_ids)!=len(set(response_ids)):raise ValueError('Duplicate physical response')
    return {'status':'verified','job_id':manifest['job_id'],'formal_experiment':False,
            'episodes_replayed':len(episodes),'tool_events_replayed':sum(row['events'] for row in episodes),
            'success_receipts':len(receipts),'response_ids':response_ids,
            'same_snapshot':selection['snapshots']['initial']['id']==selection['snapshots']['selected']['id'],
            'groups':groups,'source_exposure':source_exposure(directory),
            'events':json.loads((directory/'trust/events.json').read_text())}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    if args.output.exists():raise ValueError('Verification output exists')
    result=verify(args.run);write_json(args.output,result)
    print(json.dumps({k:v for k,v in result.items() if k not in ('groups','response_ids','events','source_exposure')}))


if __name__=='__main__':main()
