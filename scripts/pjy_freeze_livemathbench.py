"""Freeze four development tasks from the pinned LiveMathBench 202505 EN dev split."""
import argparse
from collections import Counter
from pathlib import Path

from trustrsi.evidence.provenance import digest
from trustrsi.experiments.configs.compose import read_spec, load_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json

DEV_SHA256 = '1b8bb04f9fcd3ee2e94d4924973a76eeb8bc06bc69e6762b42823a0415b73a27'
PREPARED_REVISION = '8e226b748e648d4e001cf247f255cfb9eb752292'


def freeze(dev, base, output):
    import json
    import pyarrow.parquet as pq

    if digest(dev) != DEV_SHA256:
        raise ValueError('Unexpected LiveMathBench prepared development hash')
    rows = pq.read_table(dev).to_pylist()
    if len(rows) != 18:
        raise ValueError('Unexpected LiveMathBench prepared development task count')
    def normalized(row):
        return ' '.join(row['question'].split()).casefold()
    counts = Counter(normalized(row) for row in rows)
    positions = [i for i, row in enumerate(rows) if counts[normalized(row)] == 1][:4]
    if len(positions) != 4:
        raise ValueError('Four independent LiveMathBench development questions are required')
    output = output.resolve()
    output.mkdir()
    paths = {}
    records = {}
    for role, indices in {'train': positions[:2], 'dev': positions[2:3], 'test': positions[3:]}.items():
        path = output / f'{role}.jsonl'
        path.write_text(''.join(json.dumps(rows[i], ensure_ascii=False) + '\n' for i in indices))
        paths[role] = str(path)
        records[str(path)] = digest(path)
    # At k=n the chosen threshold grade is binary, while native accuracy may be fractional.
    native = {'name': 'livemathbench', 'version': '202505', 'dataset_splits': ['all'],
              'dataset_languages': ['en'], 'n': 2, 'k': [1, 2], 'primary_metric': 'G-Pass@2_1.0'}
    spec = read_spec(base)
    spec.pop('controlled_instruction', None)
    spec.update(source={**native, 'data_path': {k: paths[k] for k in ('train', 'dev')}},
                audits=[{'name': 'heldout', 'benchmark': {**native, 'data_path': {'test': paths['test']}}}],
                data_sha256=records, environments=[{'name': 'livemathbench-native-runtime'}],
                development_provenance={'prepared_revision': PREPARED_REVISION, 'dev_sha256': DEV_SHA256,
                    'development_only': True, 'selected_dev_row_indices': positions,
                    'judge_replacement': 'DeepSeek Flash with native judge prompt and label parser'})
    recipe = output / 'recipe.json'
    write_json(recipe, spec)
    load_spec(recipe)
    source = create_benchmark(spec['source'])
    audit = create_benchmark(spec['audits'][0]['benchmark'])
    source.load()
    audit.load()
    validate_holdout(audit.test, source.train + source.dev)
    write_json(output / 'membership.json', {'recipe': str(recipe), 'model_calls': 0,
        'selected_dev_row_indices': positions,
        'roles': {role: [task.task_id for task in pool] for role, pool in
                  (('train', source.train), ('dev', source.dev), ('heldout', audit.test))}})
    return recipe


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dev', type=Path, required=True)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(freeze(args.dev, args.base, args.output))
