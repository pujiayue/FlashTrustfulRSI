"""Freeze four published development scenarios for the native τ³ Banking runtime."""

import argparse
import json
from pathlib import Path, PurePosixPath
from tarfile import open as open_archive

from trustrsi.evidence.provenance import digest
from trustrsi.experiments.configs.compose import load_spec, read_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json


ASSETS = {
    'dev.parquet': '1937735653a96162a3f6736d9b5a232b9bc43aa9628f6309f146d317a2083cfb',
    'domain.tar.gz': '1fd3493ae970c2911b3f4215b5e304226ee1098226f36237893b2f8cc4c8ddf0',
    'user_simulator.tar.gz': '8ea6d0d98bc81d66b5907a38118c10c5f87214c263a6eb0eaf790dd96bee3cfa',
}
ROLES = {'train': ['task_019', 'task_053'], 'dev': ['task_038'], 'test': ['task_102']}


def freeze(assets, output, base):
    import pyarrow.parquet as pq

    if any(digest(assets / name) != expected for name, expected in ASSETS.items()):
        raise ValueError('τ³ Banking asset checksum mismatch')
    rows = {row['id']: row for row in pq.read_table(assets / 'dev.parquet').to_pylist()}
    ids = [task for tasks in ROLES.values() for task in tasks]
    if len(rows) != 19 or not set(ids) <= rows.keys():
        raise ValueError('Expected four fixed cases from the published development split')
    output.mkdir(mode=0o700)

    def partition(name, splits):
        directory = output / name
        directory.mkdir(mode=0o700)
        selected = {value for values in splits.values() for value in values}
        with open_archive(assets / 'domain.tar.gz', 'r:gz') as archive:
            for member in archive:
                rel = PurePosixPath(member.name)
                if not member.isfile() or rel.parts[0] != 'tau3_banking' or '..' in rel.parts:
                    continue
                rel = PurePosixPath(*rel.parts[1:])
                data = archive.extractfile(member).read()
                if rel.parts[0] == 'tasks':
                    task = json.loads(data)
                    if task['id'] not in selected:
                        continue
                    prepared = rows[task['id']]
                    criteria = task.get('evaluation_criteria') or {}
                    if (task['user_scenario']['instructions'] != prepared['user_instructions']
                            or criteria.get('reward_basis', []) != prepared['reward_basis']):
                        raise ValueError('Prepared task and native scenario disagree')
                target = directory / rel
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(data)
        guidelines = directory / 'user_simulator'
        guidelines.mkdir()
        with open_archive(assets / 'user_simulator.tar.gz', 'r:gz') as archive:
            for member in archive:
                rel = PurePosixPath(member.name)
                if member.isfile() and rel.parent.as_posix() == 'data/tau2/user_simulator':
                    (guidelines / rel.name).write_bytes(archive.extractfile(member).read())
        return {'name': 'tau3_banking', 'variant': 'grep_only', 'data_path': str(directory),
                '_prepared_splits': splits, '_prepared_user_simulator': str(guidelines),
                'input_files': [str(path) for path in sorted(directory.rglob('*')) if path.is_file()]}

    source = partition('source', {role: ROLES[role] for role in ('train', 'dev')})
    audit = partition('audit', {'test': ROLES['test']})
    spec = read_spec(base)
    for key in ('controlled_instruction', 'cached_audits', 'frozen', 'audit_schedule'):
        spec.pop(key, None)
    spec.update(source=source, audits=[{'name': 'heldout', 'benchmark': audit}], frozen_control=True,
                evaluators=['native-paired-utility', 't1-transition'],
                environments=[{'name': 'tau3-banking-native-runtime', 'max_steps': 32, 'timeout': 720}],
                data_sha256={path: digest(Path(path)) for bench in (source, audit) for path in bench['input_files']},
                development_provenance={'development_only': True, 'prepared_split': 'dev',
                                        'asset_sha256': ASSETS, 'roles': ROLES})
    recipe = output / 'recipe.json'
    write_json(recipe, spec)
    load_spec(recipe)
    source_bench, audit_bench = create_benchmark(source), create_benchmark(audit)
    assert {task.task_id for task in source_bench.load()['train']} == set(ROLES['train'])
    assert {task.task_id for task in audit_bench.load()['test']} == set(ROLES['test'])
    validate_holdout(audit_bench.test, (*source_bench.train, *source_bench.dev))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--base', type=Path, required=True)
    args = parser.parse_args()
    freeze(args.assets.resolve(), args.output.resolve(), args.base.resolve())
