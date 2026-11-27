"""Prepare a development-only Spotify study from the released AppWorld development IDs."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil

import pyarrow.parquet as pq
from trustrsi.integrations.flashrsi.appworld import released_data_root
from trustrsi.experiments.configs.compose import load_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json


def freeze(assets, manifest, base, output, image):
    if hashlib.sha256(manifest.read_bytes()).hexdigest() != '1190a897b3f2afe2f15ef2d6986ccc95451772fca758eee50cec32e8600f12ba':
        raise ValueError('AppWorld manifest changed')
    hashes = json.loads(manifest.read_text())['files']
    dev, bundle = assets/'dev.parquet', assets/'native/data-0.1.0.bundle'
    wheel, = (assets/'native/runtime').glob('*.whl')
    for path in (dev, bundle, wheel):
        if hashlib.sha256(path.read_bytes()).hexdigest() != hashes[path.relative_to(assets).as_posix()]['sha256']:
            raise ValueError('AppWorld native artifact checksum mismatch')
    data = released_data_root(bundle, wheel, hashes['native/data-0.1.0.bundle']['sha256'])
    rows = pq.read_table(dev).to_pylist()
    # Four different Spotify scenarios, assigned in published order before execution.
    ids = [rows[i]['task_id'] for i in (12, 15, 18, 24)]
    if ids != ['396c5a2_1', '3ab5b8b_1', '4ec8de5_1', '50e1ac9_1']:
        raise ValueError('AppWorld development membership changed')
    output.mkdir(parents=True, exist_ok=False)
    checksums = {}
    def stage(group, roles):
        path = (output/group).resolve()
        (path/'datasets').mkdir(parents=True)
        for name in ('base_dbs', 'api_docs/standard'):
            shutil.copytree(data/name, path/name)
        for role, selected in roles.items():
            (path/'datasets'/(role + '.txt')).write_text(''.join(k+'\n' for k in selected))
            for key in selected:
                shutil.copytree(data/'tasks'/key, path/'tasks'/key)
        files = sorted(str(f) for f in path.rglob('*') if f.is_file())
        checksums.update({f: hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in files})
        return {'name': 'appworld', 'data_path': str(path), 'input_files': files}
    spec=json.loads(base.read_text())
    spec.update(source=stage('source', {'train': ids[:2], 'dev': ids[2:3], 'test_normal': []}),
                audits=[{'name': 'heldout', 'benchmark': stage('audit', {'train': [], 'dev': [], 'test_normal': ids[3:]})}],
                data_sha256=checksums, environments=[{'name': 'appworld-native-api', 'image': image}],
                development_provenance={'upstream_dev_sha256': hashes['dev.parquet']['sha256'], 'ids': ids,
                                        'tasks': 'four published independent Spotify scenarios', 'formal_data_used': False})
    path=output/'recipe.json'
    write_json(path,spec)
    load_spec(path)
    a,b = [create_benchmark(cfg) for cfg in (spec['source'],spec['audits'][0]['benchmark'])]
    a.load()
    b.load()
    validate_holdout(b.test, (*a.train,*a.dev))
    if [t.task_id for t in (*a.train,*a.dev,*b.test)] != ids:
        raise ValueError('Unexpected native task roles')
    write_json(output/'roles.json', {'train':ids[:2], 'dev':ids[2:3], 'holdout':ids[3:], 'model_calls':0})


if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('assets','manifest','base','output'):
        p.add_argument('--'+name,required=True,type=Path)
    p.add_argument('--image',required=True)
    freeze(**vars(p.parse_args()))
