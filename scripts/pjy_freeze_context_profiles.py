"""Freeze tiny development-only recipes from checksum-verified upstream dev files.

No upstream test split is read. Keep original records, native scoring and a
2-training/1-selection/1-audit split; this is an engineering sample, not a paper
experiment. Unsupported environment/judge profiles require their own adapters.
"""
import argparse
from collections import Counter
import re
import hashlib
import json
from pathlib import Path

from flashrsi.core import Trajectory
from trustrsi.experiments.configs.compose import read_spec, load_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json

PROFILES = {
    'bbeh': {'mode': 'context', 'scoring': 'official'},
    'supergpqa': {'mode': 'context', 'scoring': 'answer_letter'},
    'math': {'mode':'context', 'grading_timeout': 30},
    'nq': {'mode': 'context', 'scoring': 'text_em_f1', '_prepared_mrqa': True},
    'triviaqa': {'mode': 'context', 'scoring': 'text_em_f1', '_prepared_mrqa': True},
    'twowiki_multihopqa': {'mode': 'context', 'scoring': 'answer_text'},
    'searchqa': {'mode': 'context'},
}


def freeze(assets, output, base, profiles=None):
    import pyarrow.parquet as pq
    profiles=list(PROFILES) if profiles is None else list(profiles)
    if not profiles or len(set(profiles))!=len(profiles) or set(profiles)-PROFILES.keys():
        raise ValueError('Select distinct supported context profiles')
    output.mkdir(parents=True, exist_ok=False)
    metadata = json.loads((assets/'summary.json').read_text())
    manifest = {'scope': 'development_only', 'formal': False,
                'upstream_repo': metadata['repo'], 'revision': metadata['revision'],
                'selection': 'first four rows with unique normalized question in upstream dev file; no score-based selection',
                'upstream_test_read': False, 'benchmarks': {}}
    verified = {row.get('profile'): row for row in metadata['profiles']}
    for name in profiles:
        options=PROFILES[name]
        native_manifest = assets/(name+'.json')
        expected = verified[name]
        if (expected.get('status') != 'manifest_verified' or
                hashlib.sha256(native_manifest.read_bytes()).hexdigest() != expected['sha256']):
            raise ValueError('Upstream manifest checksum mismatch')
        upstream = json.loads(native_manifest.read_text())
        data = assets/(name+'-dev.parquet')
        raw = data.read_bytes();digest = hashlib.sha256(raw).hexdigest()
        development=(upstream['splits']['dev'] if name=='searchqa' else upstream['files']['dev.parquet'])
        count=(development['count'] if name=='searchqa' else upstream['counts']['dev'])
        if digest != development['sha256'] or len(raw) != development['bytes']:
            raise ValueError('Upstream development file checksum mismatch')
        table = pq.read_table(data)
        if table.num_rows != count or table.num_rows < 4:
            raise ValueError('Upstream development count mismatch')
        pool = table.to_pylist()
        def question(row):
            return re.sub(r'\s+', ' ', row.get('question') or row.get('problem') or row['input']).strip().casefold()
        counts=Counter(question(row) for row in pool)
        positions=[i for i,row in enumerate(pool) if counts[question(row)]==1][:4]
        if len(positions)!=4:raise ValueError('Insufficient unique developer questions')
        selected_positions=list(positions)
        rows=[pool[i] for i in positions];root = output/name;root.mkdir()
        paths = {};checksums = {}
        for role, positions in {'train':[0,1], 'dev':[2], 'test':[3]}.items():
            path = root/(role+'.jsonl')
            path.write_text(''.join(json.dumps(rows[i],ensure_ascii=False)+'\n' for i in positions))
            paths[role] = str(path.resolve());checksums[str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
        config = {'name':name, **options}
        spec = read_spec(base);spec.pop('controlled_instruction',None)
        spec['source'] = {**config, 'data_path': {k:paths[k] for k in ('train','dev')}}
        spec['audits'] = [{'name':'heldout','benchmark':{**config,'data_path':{'test':paths['test']}}}]
        spec['data_sha256'] = checksums
        recipe = root/'recipe.json';write_json(recipe,spec);load_spec(recipe)
        source = create_benchmark(spec['source']);audit = create_benchmark(spec['audits'][0]['benchmark'])
        source.load();audit.load();validate_holdout(audit.test,source.train+source.dev)
        if any(task.env != 'supplied_context' for task in source.train+source.dev+audit.test):
            raise ValueError('This preparer does not certify environment tasks')
        # Verify native scoring on every role; these are explicit scorer fixtures,
        # never agent predictions and never counted as online results.
        score_checks=[]
        math_rows = {(row.get('unique_id') or hashlib.sha256(row['problem'].encode()).hexdigest()):row
                     for row in rows} if name=='math' else {}
        for bench,tasks in [(source,source.train),(source,source.dev),(audit,audit.test)]:
            for task in tasks:
                if name=='math':row=math_rows[task.task_id]
                answer = ((row.get('answer') or row['solution']) if name=='math' else task.ground_truth)
                if name=='math' and '\\boxed' not in answer:answer='\\boxed{'+answer+'}'
                scores=bench.grade((Trajectory(task=task,status='finished',output=answer),
                                    Trajectory(task=task,status='error',output='',error_message='scorer fixture')))
                values=[score.metrics[bench.primary_metric] for score in scores]
                if values != [1.0,0.0]:raise ValueError(f'Native scorer fixture failed: {name} {task.task_id} {values}')
                score_checks.append({'task_id':task.task_id,'gold_fixture':values[0],'execution_error_fixture':values[1]})
        manifest['benchmarks'][name] = {'recipe':str(recipe.resolve()),'upstream_dev_sha256':digest,
            'upstream_dev_count':table.num_rows,'selected_row_indices':selected_positions,
            'duplicate_question_rows_excluded':sum(n for n in counts.values() if n>1),'data_sha256':checksums,'primary_metric':audit.primary_metric,
            'roles':{'train':[t.task_id for t in source.train],'dev':[t.task_id for t in source.dev],'heldout':[t.task_id for t in audit.test]},
            'scorer_fixtures':score_checks,'online_verified':False}
    write_json(output/'manifest.json',manifest)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--profiles',nargs='+',choices=sorted(PROFILES))
    parser.add_argument('--base',type=Path,required=True);args=parser.parse_args()
    result=freeze(args.assets,args.output,args.base,args.profiles)
    print(json.dumps({'profiles':len(result['benchmarks']),'model_calls':0}))

if __name__=='__main__':main()
