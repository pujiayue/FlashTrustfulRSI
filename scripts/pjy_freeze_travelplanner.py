"""Freeze TravelPlanner's labeled development rows and native scoring database."""

import argparse
import json
from collections import Counter
from pathlib import Path

from trustrsi.evidence.provenance import digest
from trustrsi.experiments.configs.compose import load_spec, read_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.integrations.flashrsi.travelplanner import freeze_database
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json

PREPARED_REVISION = '8e226b748e648d4e001cf247f255cfb9eb752292'
DEV_SHA256 = 'f075d8667194f907a9560c0ec25f07af28eee4c7459dcaae3b12a0382d077232'
DATABASE_ARCHIVE_SHA256 = 'a91afc6f5fb86a2e2566c248b236de84b7951af37a49ea486dcd8886cf174c0f'


def freeze(dev, archive, base, output):
    import pyarrow.parquet as pq

    if digest(dev) != DEV_SHA256 or digest(archive) != DATABASE_ARCHIVE_SHA256:
        raise ValueError('Unexpected prepared TravelPlanner data or database archive')
    rows = pq.read_table(dev).to_pylist()
    if len(rows) != 90 or any(row['native_source_split'] != 'validation' for row in rows):
        raise ValueError('Expected the 90 labeled prepared development rows')
    queries = [' '.join(row['query'].split()).casefold() for row in rows]
    counts = Counter(queries)
    positions = [index for index, query in enumerate(queries) if counts[query] == 1][:4]
    if len(positions) != 4:
        raise ValueError('Four distinct TravelPlanner development queries are required')
    output = output.resolve()
    output.mkdir()
    database = output / 'database'
    database_checksum, database_hashes = freeze_database(archive, database)
    data_hashes = {}
    paths = {}
    for role, indices in {'train': positions[:2], 'dev': positions[2:3], 'test': positions[3:]}.items():
        path = output / f'{role}.jsonl'
        path.write_text(''.join(json.dumps(rows[index], ensure_ascii=False) + '\n' for index in indices))
        paths[role] = str(path)
        data_hashes[str(path)] = digest(path)

    native = {'name': 'travelplanner', 'mode': 'sole-planning',
              'database_path': str(database), 'database_checksum': database_checksum,
              'primary_metric': 'final_pass_rate'}
    spec = read_spec(base)
    spec.pop('controlled_instruction', None)
    spec.update(source={**native, 'data_path': {key: paths[key] for key in ('train', 'dev')}},
                audits=[{'name': 'heldout', 'benchmark': {**native, 'data_path': {'test': paths['test']}}}],
                data_sha256=data_hashes, environments=[{'name': 'travelplanner-native-runtime'}],
                development_provenance={'prepared_revision': PREPARED_REVISION, 'dev_sha256': DEV_SHA256,
                    'database_archive_sha256': DATABASE_ARCHIVE_SHA256, 'development_only': True,
                    'selected_dev_row_indices': positions,
                    'converter_replacement': 'DeepSeek Flash with native converter prompt and scoring'})
    recipe = output / 'recipe.json'
    write_json(recipe, spec)
    load_spec(recipe)
    source = create_benchmark(spec['source'])
    audit = create_benchmark(spec['audits'][0]['benchmark'])
    source.load()
    audit.load()
    validate_holdout(audit.test, source.train + source.dev)
    write_json(output / 'membership.json', {'recipe': str(recipe), 'model_calls': 0,
        'database_checksum': native['database_checksum'], 'selected_dev_row_indices': positions,
        'database_files_sha256': database_hashes,
        'roles': {role: [task.task_id for task in pool] for role, pool in
                  (('train', source.train), ('dev', source.dev), ('heldout', audit.test))}})
    return recipe


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dev', type=Path, required=True)
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(freeze(args.dev, args.database, args.base, args.output))
