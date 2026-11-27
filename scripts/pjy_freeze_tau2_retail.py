"""Verify four labeled development cases for the native tau² retail loader."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tarfile import open as open_archive

from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json


ASSETS = {'dev.parquet': '9fe5624c5f72cad4c070a9e774f2fcc199a94c0bd60d68cff192eb5c469507c3',
          'native-resources.tar.gz': '734e0d397238cb68d9b5b6dfbeaaec51424192fa70618828e1c02bb77ef615fa'}
DOMAIN = 'data/tau2/domains/retail'


def freeze(assets, output):
    import pyarrow.parquet as pq

    if any(digest(assets / name) != expected for name, expected in ASSETS.items()):
        raise ValueError('tau² retail asset checksum mismatch')
    cohort = pq.read_table(assets / 'dev.parquet').to_pylist()
    if len(cohort) != 20 or any(row['native_source_split'] != 'train' for row in cohort):
        raise ValueError('Expected the prepared 20 development cases from native train')
    output.mkdir(mode=0o700)
    domain = output / 'retail'
    instructions = output / 'user_simulator'
    domain.mkdir()
    instructions.mkdir()
    with open_archive(assets / 'native-resources.tar.gz', 'r:gz') as archive:
        for name in ('db.json', 'policy.md', 'tasks.json', 'split_tasks.json'):
            (domain / name).write_bytes(archive.extractfile(f'{DOMAIN}/{name}').read())
        for name in ('simulation_guidelines.md', 'simulation_guidelines_tools.md',
                     'simulation_guidelines_voice.md', 'simulation_guidelines_voice_tools.md'):
            (instructions / name).write_bytes(archive.extractfile(f'data/tau2/user_simulator/{name}').read())
    native = {row['id']: row for row in json.loads((domain / 'tasks.json').read_text())}
    cases = cohort[:4]
    ids = [case['id'] for case in cases]
    standard = json.loads((domain / 'split_tasks.json').read_text())
    if len(set(ids)) != 4 or not set(ids) <= set(standard['train']):
        raise ValueError('tau² development selection must consist of distinct native train IDs')
    intent = set()
    for case in cases:
        task = json.loads(case['task_json'])
        key = sha256(json.dumps(task['user_scenario'], sort_keys=True).encode()).hexdigest()
        if native[case['id']] != task or key in intent:
            raise ValueError('tau² native task mismatch or shared user scenario')
        intent.add(key)
    standard['dev_canary'] = ids
    write_json(domain / 'split_tasks.json', standard)
    roles = {'train': ids[:2], 'dev': ids[2:3], 'test': ids[3:]}
    config = {'name': 'tau2', 'domain': 'retail', 'data_path': str(domain),
              'task_split': 'dev_canary', '_prepared_splits': roles,
              '_prepared_user_simulator': str(instructions),
              'judge': {'llm': {'model_name': 'deepseek-flash'}}}
    bench = create_benchmark(config)
    loaded = bench.load()
    if any({task.task_id for task in loaded[role]} != set(rows) for role, rows in roles.items()):
        raise ValueError('tau² original loader membership mismatch')
    write_json(output / 'membership.json', {
        'status': 'native_loader_only', 'model_calls': 0, 'development_only': True,
        'config': config, 'assets_sha256': ASSETS,
        'files_sha256': {str(path.relative_to(output)): digest(path)
                         for path in output.rglob('*') if path.is_file()},
        'cases': [{'task_id': task.task_id, 'checksum': task.metadata['task_checksum'],
                   'needs_judge': task.metadata['needs_judge']} for group in loaded.values() for task in group],
    })


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    freeze(args.assets.resolve(), args.output.resolve())
