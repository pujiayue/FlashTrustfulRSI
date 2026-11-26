"""Add a dev task from the author's training side, without consulting model scores."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from scripts.prepare_t1_native_domains import checked,private_tests,LIVE_CODE_SHA256,LIVE_CODE_TASKS
from trustrsi.benchmarks.evoagentbench import released_membership
from trustrsi.benchmarks.evoagentbench_livecode import DATA_REVISION,GRADER_REVISION,GRADER_SHA256
from trustrsi.provider import write_json


def prepare(shard,release,output,grader):
    from trustrsi.integrations import livecode_judge
    verifier=checked(grader,GRADER_SHA256).read_bytes()
    members=released_membership(release)['domains']['Code Implementation']
    pool=[json.loads(line) for line in checked(shard,LIVE_CODE_SHA256).read_text().splitlines() if line]
    def decode(row):
        tests=json.loads(row['public_test_cases'])+private_tests(row['private_test_cases'])
        if row['starter_code'] or any(case['testtype']!='stdin' for case in tests):return None
        return {'task_id':row['question_id'],'question':row['question_content'],'tests':tests}
    fixed={role:next(row for row in pool if row['question_id']==name) for role,name in LIVE_CODE_TASKS.items()}
    candidates=[row for row in pool if row['question_id'] in members['train'] and row['question_id']!=LIVE_CODE_TASKS['train']]
    selected=next((record for row in candidates if (record:=decode(row)) is not None),None)
    if selected is None:raise ValueError('No additional author-training stdin task available')
    rows={'train':[decode(fixed['train']),selected],'test':[decode(fixed['test'])]}
    if any(row is None or row['task_id'] not in members[role] for role,items in rows.items() for row in items):
        raise ValueError('Selected tasks do not belong to author roles')
    output.mkdir(mode=0o700)
    (output/'verifier').mkdir()
    (output/'verifier/testing_util.py').write_bytes(verifier)
    (output/'verifier/run.py').write_bytes(Path(livecode_judge.__file__).read_bytes())
    hashes={}
    for role,items in rows.items():
        raw=(json.dumps(items,ensure_ascii=False)+'\n').encode()
        (output/(role+'.json')).write_bytes(raw);hashes[role]=sha256(raw).hexdigest()
    manifest={'revision':DATA_REVISION,'shard_sha256':LIVE_CODE_SHA256,'grader_revision':GRADER_REVISION,
        'grader_sha256':GRADER_SHA256,'sha256':hashes,
        'source_roles':{'train':[LIVE_CODE_TASKS['train']],'dev':[selected['task_id']]},
        'heldout':[LIVE_CODE_TASKS['test']],'scope':'development_only','formal':False,
        'selection':'retain earlier developer train/test; first remaining author-train stdin task in pinned shard order becomes dev; no model scores used',
        'tasks':{role:[{'task_id':row['task_id'],'test_count':len(row['tests'])} for row in items] for role,items in rows.items()}}
    write_json(output/'manifest.json',manifest)
    return manifest


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('shard','release','output','grader'):p.add_argument('--'+name,type=Path,required=True)
    args=p.parse_args();print(json.dumps(prepare(args.shard,args.release,args.output,args.grader),indent=2))
