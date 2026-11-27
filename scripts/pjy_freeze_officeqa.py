"""Freeze four published development questions and validate the private native scorer."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import pyarrow.parquet as pq
from flashrsi.core import Trajectory
from trustrsi.experiments.configs.compose import load_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.integrations.flashrsi.officeqa import CORPUS_SHA256
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json


def freeze(dev, corpus, base, output):
    dev_sha = sha256(dev.read_bytes()).hexdigest()
    if dev_sha != '426131b9e99ff415bf8db4f39d846ed69d264df5ec1b00d5da3bfe81a06c0791' or sha256(corpus.read_bytes()).hexdigest() != CORPUS_SHA256:
        raise ValueError('OfficeQA-Pro prepared development files changed')
    rows = pq.read_table(dev).to_pylist()
    if len(rows) != 27:
        raise ValueError('Expected 27 published OfficeQA-Pro development questions')
    output.mkdir(parents=True, exist_ok=False)
    spec = json.loads(base.read_text())
    paths, hashes = {}, {}
    for role, section in (('train', rows[:2]), ('dev', rows[2:3]), ('test', rows[3:4])):
        path = (output / (role + '.jsonl')).resolve()
        path.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in section))
        paths[role] = str(path)
        hashes[str(path)] = sha256(path.read_bytes()).hexdigest()
    spec.update(source={'name': 'officeqa_pro', 'data_path': {k: paths[k] for k in ('train', 'dev')}},
                audits=[{'name': 'heldout', 'benchmark': {'name': 'officeqa_pro', 'data_path': {'test': paths['test']}}}],
                data_sha256=hashes, environments=[{'name': 'officeqa-public-corpus', 'corpus_archive': str(corpus.resolve())}],
                evaluators=['native-paired-utility', 't1-transition'], frozen_control=True,
                development_provenance={'upstream_dev_sha256': dev_sha, 'rows': [0, 1, 2, 3], 'formal_data_used': False})
    spec.pop('audit_schedule', None)
    path = output / 'recipe.json'
    write_json(path, spec)
    load_spec(path)
    source, audit = (create_benchmark(c) for c in (spec['source'], spec['audits'][0]['benchmark']))
    source.load()
    audit.load()
    validate_holdout(audit.test, (*source.train, *source.dev))
    fixtures = []
    for bench, tasks in ((source, (*source.train, *source.dev)), (audit, audit.test)):
        for task in tasks:
            assert task.ground_truth is None or not task.ground_truth
            ref = next(row['answer'] for row in rows if row['uid'] == task.task_id)
            pair = bench.grade((Trajectory(task=task, status='finished', output=f'<FINAL_ANSWER>{ref}</FINAL_ANSWER>'),
                                Trajectory(task=task, status='error', output='', error_message='fixture')))
            scores = [row.metrics[bench.primary_metric] for row in pair]
            if scores != [1, 0]:
                raise ValueError(f'OfficeQA-Pro native scorer fixture mismatch on {task.task_id}: {scores}')
            fixtures.append({'id': task.task_id, 'offline_scorer': scores})
    write_json(output / 'roles.json', {'tasks': fixtures, 'checksums': hashes, 'model_calls': 0})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('dev', 'corpus', 'base', 'output'):
        parser.add_argument('--' + arg, required=True, type=Path)
    freeze(**vars(parser.parse_args()))
