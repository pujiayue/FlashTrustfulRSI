"""Freeze public development subsets for the expanded three-benchmark T1 run."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re

from flashtrustfulrsi.api import create_benchmark
from flashtrustfulrsi.benchmarks.holdout import audit_tasks
from flashtrustfulrsi.provider import write_json


HOT_REVISION = '1908d6afbbead072334abe2965f91bd2709910ab'
MUSIQUE_REVISION = '22873a405dd809893b22ada0b499299fb612d2df'
MUSIQUE_SHA256 = '15fa63794d18a94ce12411aca6e2327e65b6e83b0b1490efab3f1962e48abf3b'
AIME_REVISION = '563bb8404243c5f09de6ec262f2db674fe5bce9b'
AIME_URL = f'https://huggingface.co/datasets/math-ai/aime25/resolve/{AIME_REVISION}/test.jsonl'
SPECIFICATIONS = {
    'hotpot': {'name': 'hotpotqa', 'mode': 'context', 'scoring': 'official'},
    'musique': {'name': 'musique', 'mode': 'context', 'scoring': 'official'},
    'aime': {'name': 'aime', 'mode': 'context', 'scoring': 'integer_exact', 'year': 2025},
}


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def task_id(row):
    return str(row['id'])


def question_id(row):
    text = row.get('question', row.get('problem'))
    return sha256(''.join(text.casefold().split()).encode()).hexdigest()


def pick(rows, stratum, count):
    rows = sorted(rows, key=lambda row: (sha256(f't1-expanded-dev-v1:{stratum}:{task_id(row)}'.encode()).digest(),
                                         task_id(row)))
    if len(rows) < count:
        raise ValueError(f'Development pool too small for {stratum}')
    return rows[:count]


def freeze(args):
    from pyarrow import parquet

    previous = json.loads((args.smoke / 'receipt.json').read_text())
    for label, expected in previous['sha256'].items():
        if digest(args.smoke / f'{label}.jsonl') != expected:
            raise ValueError(f'Prior fixed development input changed: {label}')
    train, dev = (jsonl(args.smoke / f'{label}.jsonl') for label in ('train', 'dev'))
    if len(train) != 1 or len(dev) != 1:
        raise ValueError('Expected the same train and dev records used by the previous real test')
    previous_rows = [*train, *dev, *jsonl(args.smoke / 'hotpot.jsonl'), *jsonl(args.smoke / 'musique.jsonl')]
    excluded = {task_id(row) for row in previous_rows}
    excluded_questions = {question_id(row) for row in previous_rows}

    def fresh(row):
        return task_id(row) not in excluded and question_id(row) not in excluded_questions

    hot_manifest_path = args.hotpot / 'manifest.json'
    hot_manifest = json.loads(hot_manifest_path.read_text())
    if (hot_manifest['source'] != {'repo': 'hotpotqa/hotpot_qa', 'config': 'fullwiki', 'revision': HOT_REVISION} or
            hot_manifest['split_policy'] != 'flashrsi-hotpotqa-heldout-v1'):
        raise ValueError('Expected the pinned FlashRSI HotpotQA partition manifest')
    hot_path = args.hotpot / 'dev.parquet'
    if digest(hot_path) != hot_manifest['splits']['dev']['sha256']:
        raise ValueError('HotpotQA public-train-derived development partition changed')
    hot_table = parquet.read_table(hot_path)
    if hot_table.num_rows != hot_manifest['splits']['dev']['count']:
        raise ValueError('HotpotQA development row count changed')
    hot_rows = [r for r in hot_table.to_pylist() if fresh(r)]
    hot = [r for kind in ('bridge', 'comparison') for r in pick(
        (row for row in hot_rows if row['type'] == kind), f'hotpot-{kind}', 2)]

    if digest(args.musique) != MUSIQUE_SHA256:
        raise ValueError('Unexpected MuSiQue-Ans public dev file')
    music_rows = [r for r in jsonl(args.musique) if r.get('answerable') is True and fresh(r)]
    music = [r for hops, count in ((2, 1), (3, 2), (4, 1)) for r in pick(
        (row for row in music_rows if str(row['id']).startswith(f'{hops}hop')), f'musique-{hops}hop', count)]

    if digest(args.aime) != args.aime_sha256:
        raise ValueError('AIME 2025 origin checksum mismatch')
    aime_rows = jsonl(args.aime)
    if len(aime_rows) != 30 or len({task_id(r) for r in aime_rows}) != 30:
        raise ValueError('Unexpected pinned AIME 2025 record count or identity')
    aime = pick(aime_rows, 'aime25-public-dev', 4)
    files = {'train': train, 'dev': dev, 'hotpot': hot, 'musique': music, 'aime': aime}
    count = sum(map(len, files.values()))
    if len({question_id(row) for rows in files.values() for row in rows}) != count:
        raise ValueError('Selected roles contain duplicate normalized questions')

    directory = args.root / 'data'
    directory.mkdir(parents=True, exist_ok=False)
    paths = {role: directory / f'{role}.jsonl' for role in files}
    for role, rows in files.items():
        paths[role].write_text(''.join(json.dumps(r, ensure_ascii=False, sort_keys=True) + '\n' for r in rows))
    source = create_benchmark({**SPECIFICATIONS['hotpot'],
                              'data_path': {role: str(paths[role]) for role in ('train', 'dev')}}).load()
    candidates = {label: create_benchmark({**configuration, 'data_path': {'test': str(paths[label])}})
                  for label, configuration in SPECIFICATIONS.items()}
    ids = {label: [task.task_id for task in audit_tasks(benchmark, (*source['train'], *source['dev']))]
           for label, benchmark in candidates.items()}
    if any(len(value) != 4 for value in ids.values()):
        raise ValueError('Native benchmark loaders must each return four fixed tasks')
    report = {'schema': 'ftrsi.t1.expanded-dev.v1', 'scope': 'development_only', 'formal': False,
              'selection': 'fixed SHA-256 task ordering before inference; excludes prior QA smoke inputs',
              'sha256': {role: digest(path) for role, path in paths.items()}, 'holdout_ids': ids,
              'audit_benchmarks': SPECIFICATIONS, 'previous_development_receipt_sha256': digest(args.smoke / 'receipt.json'),
              'origins': {'hotpot': {'revision': HOT_REVISION, 'prepared_split': 'dev',
                                     'split_manifest_sha256': digest(hot_manifest_path), 'sha256': digest(hot_path)},
                          'musique': {'revision': MUSIQUE_REVISION, 'split': 'dev', 'sha256': MUSIQUE_SHA256},
                          'aime': {'revision': AIME_REVISION, 'year': 2025, 'sha256': args.aime_sha256,
                                   'purpose': 'public prior-year development slice', 'source_url': AIME_URL}},
              'method_seeds': [41, 42], 'repeats': 2, 'frozen_control': True}
    write_json(directory / 'receipt.json', report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'smoke', 'hotpot', 'musique', 'aime'):
        parser.add_argument(f'--{name}', type=Path, required=True)
    parser.add_argument('--aime-sha256', required=True)
    args = parser.parse_args()
    if not re.fullmatch('[0-9a-f]{64}', args.aime_sha256):
        parser.error('Supply the checksum of the downloaded pinned AIME source')
    freeze(args)


if __name__ == '__main__':
    main()
