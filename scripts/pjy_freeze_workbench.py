"""Freeze four WorkBench development rows and the pinned native simulator."""
import argparse
import csv
from pathlib import Path
import shutil
import tarfile

from trustrsi.evidence.provenance import digest
from trustrsi.experiments.configs.compose import read_spec
from trustrsi.provider import write_json

ARCHIVE_SHA256 = '2a419121f5153f0ff14574e6b7e7b0cb956f4516aa0605f30d3240295e057b4b'
DEV_SHA256 = '06a5b54d41085be92f2d6d5e7c4c7c60bd279876e830035e070bd82f4f707228'


def main():
    import pyarrow.parquet as pq
    from flashrsi.benchmarks.workbench import DATABASE_FILES, DOMAINS

    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--archive', type=Path, required=True)
    args.add_argument('--dev', type=Path, required=True)
    args.add_argument('--base', type=Path, required=True)
    args.add_argument('--output', type=Path, required=True)
    args.add_argument('--python', required=True)
    config = args.parse_args()
    if digest(config.archive) != ARCHIVE_SHA256 or digest(config.dev) != DEV_SHA256:
        raise ValueError('WorkBench prepared release files do not match the pinned hashes')
    root = config.output.resolve()
    root.mkdir()
    assets = root / 'native'
    with tarfile.open(config.archive) as archive:
        if any(not (member.isdir() or member.isfile()) for member in archive.getmembers()):
            raise ValueError('WorkBench archive entries must be directories or regular files')
        archive.extractall(assets, filter='data')

    rows = pq.read_table(config.dev).to_pylist()
    selected = []
    templates = set()
    for index, row in enumerate(rows):
        # Choose by source order and distinct templates before any execution.
        if row['domain'] not in ('calendar', 'project_management', 'customer_relationship_manager'):
            continue
        if row['base_template'] in templates:
            continue
        templates.add(row['base_template'])
        selected.append((index, row))
        if len(selected) == 4:
            break
    if len(selected) != 4 or len({row['task_id'] for _, row in selected}) != 4:
        raise ValueError('Four disjoint WorkBench development rows are required')

    def benchmark(name, picked, role):
        directory = root / name
        for filename in DATABASE_FILES:
            target = directory / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(assets / 'data' / filename, target)
        for domain in DOMAINS:
            path = Path(f'processed/tasks_and_outcomes/{domain}_tasks_and_outcomes.csv')
            dest = directory / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with (assets / 'data' / path).open(newline='', encoding='utf-8') as original:
                reader = csv.DictReader(original)
                domain_rows = [row for _, row in picked if row['domain'] == domain]
                matches = [row for row in reader if any(
                    row['task'] == item['task'] and row['outcome'] == item['outcome']
                    for item in domain_rows)]
                if len(matches) != len(domain_rows):
                    raise ValueError('Prepared WorkBench row differs from native CSV')
                with dest.open('w', newline='', encoding='utf-8') as stream:
                    writer = csv.DictWriter(stream, fieldnames=reader.fieldnames)
                    writer.writeheader()
                    writer.writerows(matches)
        return {'name': 'workbench', 'data_path': str(directory), '_prepared_root': str(assets),
                'split': {split: int(split == role) for split in ('train', 'dev', 'test')},
                'input_files': [str(path) for path in sorted(directory.rglob('*')) if path.is_file()]}

    spec = read_spec(config.base)
    source = benchmark('source', selected[:3], 'train')
    source['source_roles'] = {
        'train': [row['task_id'] for _, row in selected[:2]], 'dev': [selected[2][1]['task_id']]}
    heldout = benchmark('heldout', selected[3:], 'test')
    spec.update(source=source, audits=[{'name': 'heldout', 'benchmark': heldout}],
                data_sha256={path: digest(Path(path)) for path in source['input_files'] + heldout['input_files']},
                environments=[{'name': 'workbench-native-runtime', 'assets': str(assets),
                               'python': config.python, 'data_paths': [source['data_path'], heldout['data_path']],
                               'native_files': {str(path.relative_to(assets)): digest(path)
                                                for path in sorted(assets.rglob('*')) if path.is_file()}}],
                development_provenance={'prepared_revision': '8e226b748e648d4e001cf247f255cfb9eb752292',
                                        'archive_sha256': ARCHIVE_SHA256, 'dev_sha256': DEV_SHA256,
                                        'development_only': True, 'selected_rows': [
                                            {'index': index, 'task_id': row['task_id'], 'domain': row['domain'],
                                             'role': ('train', 'train', 'dev', 'heldout')[position]}
                                            for position, (index, row) in enumerate(selected)]})
    write_json(root / 'recipe.json', spec)


if __name__ == '__main__':
    main()
