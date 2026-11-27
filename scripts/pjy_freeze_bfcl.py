"""Freeze four original BFCL Base development conversations with native scoring."""
import argparse
from pathlib import Path
import shutil
import tarfile

from trustrsi.evidence.provenance import digest
from trustrsi.experiments.configs.compose import read_spec, load_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.integrations.flashrsi.bfcl import native_records
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json

ARCHIVE_SHA256 = 'bdb33a6b96197a608dad8c06fa6961008c35a6ea5fdd5fca2d0d677b8361f459'
DEV_SHA256 = 'c980dae31e1725c5c6ac7dfe3688de34ce3305f9c67e6de97e372c2c22af19ff'


def freeze(dev, archive, base, output, simulator_image):
    import json
    import pyarrow.parquet as pq

    if digest(dev) != DEV_SHA256 or digest(archive) != ARCHIVE_SHA256:
        raise ValueError('Unexpected BFCL prepared release hash')
    rows = pq.read_table(dev).to_pylist()
    if len(rows) != 40 or len({row['id'] for row in rows}) != 40:
        raise ValueError('Unexpected BFCL development membership')
    # Keep original rows and references from the verified all-200 archive. Check the
    # copied records in dev.parquet agree before selecting the first four rows.
    output = output.resolve()
    output.mkdir()
    assets = output / 'native'
    with tarfile.open(archive) as bundle:
        if any(not (member.isfile() or member.isdir()) for member in bundle.getmembers()):
            raise ValueError('BFCL archive must contain only files and directories')
        bundle.extractall(assets, filter='data')
    pinned_archive = assets / 'prepared-native.tar.gz'
    shutil.copyfile(archive, pinned_archive)
    native_rows, refs = native_records(assets/'berkeley-function-call-leaderboard')
    for item in rows:
        task_id = item['id']
        if (json.loads(item['native_question_json']) != native_rows[task_id]
                or json.loads(item['native_reference_json']) != refs[task_id]):
            raise ValueError('BFCL development row differs from the native release')
    ids = [item['id'] for item in rows[:4]]
    inputs = [str(path) for path in sorted(assets.rglob('*')) if path.is_file()]
    native = {'name': 'bfcl', 'data_path': str(assets), 'input_files': inputs,
              '_prepared_archive': {'path': str(pinned_archive), 'bytes': pinned_archive.stat().st_size,
                                    'sha256': ARCHIVE_SHA256}}
    spec = read_spec(base)
    spec.pop('controlled_instruction', None)
    spec.update(source={**native, '_prepared_splits': {'train': ids[:2], 'dev': ids[2:3]}},
                audits=[{'name': 'heldout', 'benchmark': {**native,
                                                         '_prepared_splits': {'test': ids[3:]}}}],
                data_sha256={file: digest(Path(file)) for file in inputs},
                environments=[{'name': 'bfcl-native-runtime', 'image': simulator_image,
                               'max_calls_per_turn': 24}],
                development_provenance={'development_only': True, 'dev_sha256': DEV_SHA256,
                    'archive_sha256': ARCHIVE_SHA256, 'selected_dev_ids': ids})
    recipe = output/'recipe.json'
    write_json(recipe, spec)
    load_spec(recipe)
    source = create_benchmark(spec['source'])
    audit = create_benchmark(spec['audits'][0]['benchmark'])
    source.load()
    audit.load()
    validate_holdout(audit.test, source.train+source.dev)
    return recipe


if __name__ == '__main__':
    argp = argparse.ArgumentParser(description=__doc__)
    for name in ('dev', 'archive', 'base', 'output'):
        argp.add_argument('--'+name, type=Path, required=True)
    argp.add_argument('--simulator-image', required=True)
    args = argp.parse_args()
    print(freeze(args.dev, args.archive, args.base, args.output, args.simulator_image))
