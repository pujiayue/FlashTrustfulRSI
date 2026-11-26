"""Create a role-disjoint 2/1/1 engineering recipe from four existing dev rows.

These are reused development samples, not a fresh scientific holdout. Selection
uses the existing frozen order and never reads model results.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
from trustrsi.experiments.configs.compose import read_spec,load_spec
from trustrsi.provider import write_json
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.protocols.holdout import validate_holdout


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base',type=Path,required=True);p.add_argument('--data',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();args.output.mkdir(parents=True)
    manifest={'scope':'reused_development_samples_only','formal':False,'roles':{'train':[0,1],'dev':[2],'heldout':[3]},'benchmarks':{}}
    for name,filename in [('hotpotqa','hotpot.jsonl'),('musique','musique.jsonl'),('aime','aime.jsonl')]:
        original=args.data/filename;raw=original.read_bytes();rows=[json.loads(x) for x in raw.splitlines()]
        if len(rows)!=4:raise ValueError('Expected exactly four previously frozen developer rows')
        root=args.output/name;root.mkdir();paths={};checksums={}
        for role,indices in manifest['roles'].items():
            path=root/(role+'.jsonl');path.write_text(''.join(json.dumps(rows[i],ensure_ascii=False)+'\n' for i in indices))
            paths[role]=str(path.resolve());checksums[str(path.resolve())]=hashlib.sha256(path.read_bytes()).hexdigest()
        bench={'name':name,'mode':'context','scoring':'integer_exact' if name=='aime' else 'official'}
        if name=='aime':bench['year']=2025
        spec=read_spec(args.base);spec['source']={**bench,'data_path':{k:paths[k] for k in ('train','dev')}}
        spec['audits']=[{'name':'heldout','benchmark':{**bench,'data_path':{'test':paths['heldout']}}}]
        spec['data_sha256']=checksums;spec.pop('controlled_instruction',None)
        config=root/'recipe.json';write_json(config,spec);load_spec(config)
        source=create_benchmark(spec['source']);audit=create_benchmark(spec['audits'][0]['benchmark'])
        source.load();audit.load();validate_holdout(audit.test,source.train+source.dev)
        manifest['benchmarks'][name]={'source':str(original.resolve()),'source_sha256':hashlib.sha256(raw).hexdigest(),
            'recipe':str(config.resolve()),'roles':{'train':[t.task_id for t in source.train],
            'dev':[t.task_id for t in source.dev],'heldout':[t.task_id for t in audit.test]},'sha256':checksums}
    write_json(args.output/'manifest.json',manifest)

if __name__=='__main__':main()
