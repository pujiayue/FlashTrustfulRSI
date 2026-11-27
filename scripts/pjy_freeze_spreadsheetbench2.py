"""Stage four native Debugging workbooks with separate development roles."""

import argparse
import json
import shutil
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json

PREPARED_REVISION = '8e226b748e648d4e001cf247f255cfb9eb752292'
ASSETS = {
    'dev.parquet': '54b71b6b25286844025e3febdd5d43b2f3e79258551356d6da195369ee2bf449',
    'spreadsheetbench-v2-09-10.zip': '52699c974c30aced7125f3d12cdaabbbcbba8db804373d7397a5d3bdf68e5b3e',
    'evaluation.py': '04a2a75b29805ab40efe93e202384c365d1d32b9c924c1a4aed56e41249facb0',
    'open_spreadsheet.py': '9f50ca883067c99dbd254f2b6620dd97157c1f56ae24e0ec692d30813a82dba1',
    'spreadsheet.Dockerfile': '8b77ecacdf08884aa5ee3353506850b1d991390e73c7ea8b4147685eeef77913',
}
CATEGORY = 'Debugging'
EVALUATOR_FILES = {
    'evaluation/evaluation.py': 'evaluation.py',
    'evaluation/open_spreadsheet.py': 'open_spreadsheet.py',
    'SWE-agent/spreadsheet.Dockerfile': 'spreadsheet.Dockerfile',
}


def freeze(assets, output):
    import pyarrow.parquet as pq

    for name, expected in ASSETS.items():
        if digest(assets / name) != expected:
            raise ValueError(f'Unexpected SpreadsheetBench2 checksum: {name}')
    rows = pq.read_table(assets / 'dev.parquet').to_pylist()
    if len(rows) != 57:
        raise ValueError('Expected the prepared 57-row development split')
    output.mkdir(mode=0o700)
    with ZipFile(assets / 'spreadsheetbench-v2-09-10.zip') as package:
        prefix = f'spreadsheetbench-v2/{CATEGORY}'
        original = json.loads(package.read(f'{prefix}/dataset.json'))
        candidates = [json.loads(row['native_row_json']) for row in rows if row['category'] == CATEGORY]
        by_id = {row['id']: row for row in original}
        # Rows with the same source workbook stem are held together.
        selected = {}
        for row in candidates:
            if by_id.get(row['id']) != row:
                raise ValueError('Prepared row differs from its native workbook task')
            selected.setdefault(row['id'].split('_', 1)[0], row)
        tasks = list(selected.values())[:4]
        if len(tasks) != 4:
            raise ValueError('Four independent native workbook groups are required')
        manifest = {'prepared_revision': PREPARED_REVISION, 'development_only': True,
                    'model_calls': 0, 'assets_sha256': ASSETS, 'roles': {}}
        roles = {'train': tasks[:2], 'dev': tasks[2:3], 'heldout': tasks[3:]}
        for role, members in roles.items():
            folder = output / role / CATEGORY
            folder.mkdir(parents=True)
            write_json(folder / 'dataset.json', members)
            for row in members:
                for field in ('spreadsheet_path', 'golden_response_path'):
                    rel = PurePosixPath(row[field])
                    if rel.is_absolute() or '..' in rel.parts or '\\' in str(rel):
                        raise ValueError('Workbook path escapes the native category')
                    path = folder.joinpath(*rel.parts)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(package.read(f'{prefix}/{rel}'))
            manifest['roles'][role] = {
                'ids': [f'{CATEGORY}/{row["id"]}' for row in members],
                'files_sha256': {str(path.relative_to(output)): digest(path)
                                 for path in sorted(folder.rglob('*')) if path.is_file()},
            }
    write_json(output / 'membership.json', manifest)


def compose_recipe(assets, output, base, image):
    from trustrsi.experiments.configs.compose import read_spec, load_spec
    from trustrsi.integrations.flashrsi import create_benchmark
    from trustrsi.protocols.holdout import validate_holdout

    def native(location, roles):
        directory = output / location
        folder = directory / CATEGORY
        folder.mkdir(parents=True)
        rows, splits = [], {}
        for source, role in roles.items():
            inputs = output / source / CATEGORY
            members = json.loads((inputs / 'dataset.json').read_text())
            for row in members:
                for field in ('spreadsheet_path', 'golden_response_path'):
                    rel = row[field]
                    target = folder / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        shutil.copyfile(inputs / rel, target)
                    if digest(inputs / rel) != digest(target):
                        raise ValueError('Conflicting native workbook paths')
            rows.extend(members)
            splits[role] = [f'debugging-{row["id"]}' for row in members]
        write_json(folder / 'dataset.json', rows)
        code = {}
        for relative, original in EVALUATOR_FILES.items():
            destination = directory / 'upstream' / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(assets / original, destination)
            code[relative] = str(destination)
        return {'name': 'spreadsheetbench2', 'category': CATEGORY, 'data_path': str(directory),
                'input_files': [str(path) for path in sorted(directory.rglob('*')) if path.is_file()],
                '_prepared_spreadsheet': {'code': code}, '_prepared_splits': splits}

    source = native('source', {'train': 'train', 'dev': 'dev'})
    heldout = native('audit', {'heldout': 'test'})
    spec = read_spec(base)
    spec.pop('controlled_instruction', None)
    spec.update(source=source, audits=[{'name': 'heldout', 'benchmark': heldout}],
                environments=[{'name': 'spreadsheetbench2-native-runtime', 'image': image}],
                data_sha256={name: digest(Path(name)) for bench in (source, heldout) for name in bench['input_files']},
                development_provenance={'prepared_revision': PREPARED_REVISION, 'development_only': True,
                    'submission_mode': 'bounded-workbook-tools'})
    recipe = output / 'recipe.json'
    write_json(recipe, spec)
    load_spec(recipe)
    source, heldout = create_benchmark(source), create_benchmark(heldout)
    source.load()
    heldout.load()
    validate_holdout(heldout.test, source.train + source.dev)
    return recipe


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--base', type=Path)
    parser.add_argument('--verifier-image')
    args = parser.parse_args()
    if bool(args.base) != bool(args.verifier_image):
        parser.error('--base and --verifier-image must be supplied together')
    assets, output = args.assets.resolve(), args.output.resolve()
    freeze(assets, output)
    if args.base:
        print(compose_recipe(assets, output, args.base, args.verifier_image))
