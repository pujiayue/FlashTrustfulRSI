"""Rebuild the exact private ALFWorld and LiveCodeBench development slices."""

import argparse
from base64 import b64decode
from contextlib import ExitStack
from hashlib import file_digest, sha256
import json
from pathlib import Path
from pickletools import genops
from zipfile import ZipFile
from zlib import decompress

from trustrsi.benchmarks.evoagentbench import released_membership
from trustrsi.benchmarks import evoagentbench_gdpval as gdp
from trustrsi.benchmarks.evoagentbench_livecode import DATA_REVISION, GRADER_REVISION, GRADER_SHA256

ALFWORLD_ARCHIVES = {
    'game.zip': '5df77ea759f2211a4106082839ddbbb790f1ba4e7d097ed732cf453f72aa36cf',
    'traj.zip': '25171f16e20ad7b048c47275c45b0babf3aa1cbab29cec97387922350a9844bc',
}
ALFWORLD_RECORDS = {
    'train': (
        'train/pick_and_place_simple-AlarmClock-None-Desk-307/trial_T20190907_072303_146844',
        'train/pick_and_place_simple-AlarmClock-None-Desk-307/trial_T20190907_072329_828593',
    ),
    'test': ('valid_unseen/pick_and_place_simple-Mug-None-Desk-308/trial_T20190908_125200_737896',),
}
LIVE_CODE_TASKS = {'train': 'abc399_a', 'test': 'abc397_a'}
LIVE_CODE_SHA256 = 'bb4c364f71921c4495a6ad15abe1a927350b720009f4933e2e71f8af0f6fd1f5'
GDPVAL_TASKS = {'train': '6436ff9e-c5f2-47ba-9aaa-49d89b0594ab',
                'test': '8f9e8bcd-6102-40da-ab76-23f51d8b21fa'}
GDPVAL_TABLE_SHA256 = 'f8422fab9b21d90c0ee5f0659842ab666d418cb8940842918f9f4b0df7ae0202'
GDPVAL_RUBRIC_SHA256 = '9a34b89767cb465f9392f17171caeeb8d1954f8a3fa9f95d4e6afa9e7d675716'
GDPVAL_REFERENCE_SHA256 = 'cccea9199916ff3540f7672879993284c73784c5c2e425bf2652ec3ca702bb55'


def checked(path, digest):
    with path.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != digest:
            raise ValueError(f'Wrong official asset hash: {path.name}')
    return path


def manifest_file(output, value):
    (output / 'manifest.json').write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def alfworld(args):
    args.output.mkdir(mode=0o700)
    with ExitStack() as stack:
        game, annotation = (stack.enter_context(ZipFile(checked(path, digest))) for path, digest in
                            zip((args.games, args.annotations), ALFWORLD_ARCHIVES.values()))
        selected = {}
        for role, records in ALFWORLD_RECORDS.items():
            selected[role] = []
            for key in records:
                relative = Path('json_2.1.1') / key
                directory = args.output / role / relative
                directory.mkdir(parents=True)
                record = {'task_id': f'alfworld/{key}'}
                for archive, filename, field in ((game, 'game.tw-pddl', 'game_sha256'),
                                                 (annotation, 'traj_data.json', 'annotation_sha256')):
                    payload = archive.read((relative / filename).as_posix())
                    (directory / filename).write_bytes(payload)
                    record[field] = sha256(payload).hexdigest()
                selected[role].append(record)
    manifest_file(args.output, {'archives': ALFWORLD_ARCHIVES, 'selected': selected})


def private_tests(encoded):
    ops = [(op.name, value) for op, value, _ in genops(decompress(b64decode(encoded, validate=True))) if op.name != 'FRAME']
    if [name for name, _ in ops] not in (['PROTO', 'BINUNICODE', 'MEMOIZE', 'STOP'],
                                       ['PROTO', 'SHORT_BINUNICODE', 'MEMOIZE', 'STOP']):
        raise ValueError('Expected a literal JSON string in the frozen LiveCodeBench shard')
    return json.loads(ops[1][1])


def livecode(args):
    members = released_membership(args.release)['domains']['Code Implementation']
    if any(task not in members[role] for role, task in LIVE_CODE_TASKS.items()):
        raise ValueError('The selected IDs differ from the official EvoAgentBench split')
    grader = checked(args.grader, GRADER_SHA256).read_bytes()
    with checked(args.shard, LIVE_CODE_SHA256).open(encoding='utf-8') as stream:
        rows = [row for row in map(json.loads, stream) if row['question_id'] in LIVE_CODE_TASKS.values()]
    indexed = {row['question_id']: row for row in rows}
    if len(rows) != len(LIVE_CODE_TASKS) or set(indexed) != set(LIVE_CODE_TASKS.values()):
        raise ValueError('Missing or duplicated LiveCodeBench task')
    args.output.mkdir(mode=0o700)
    runtime = args.output / 'verifier'
    runtime.mkdir()
    (runtime / 'testing_util.py').write_bytes(grader)
    (runtime / 'run.py').write_bytes(Path(__file__).with_name('_t1_livecode_judge.py').read_bytes())
    hashes, counts = {}, {}
    for role, task in LIVE_CODE_TASKS.items():
        row = indexed[task]
        public = json.loads(row['public_test_cases'])
        private = private_tests(row['private_test_cases'])
        tests = [*public, *private]
        if row['starter_code'] or any(case['testtype'] != 'stdin' for case in tests):
            raise ValueError('Only the selected stdin-based tasks are supported')
        record = {'task_id': task, 'question': row['question_content'], 'tests': tests}
        payload = (json.dumps([record], ensure_ascii=False) + '\n').encode()
        (args.output / f'{role}.json').write_bytes(payload)
        hashes[role] = sha256(payload).hexdigest()
        counts[role] = {'id': task, 'public_tests': len(public), 'private_tests': len(private)}
    manifest_file(args.output, {'revision': DATA_REVISION, 'shard': 'test6.jsonl', 'shard_sha256': LIVE_CODE_SHA256,
        'grader_revision': GRADER_REVISION, 'grader_sha256': GRADER_SHA256, 'sha256': hashes, 'tasks': counts})


def gdpval(args):
    from pyarrow.parquet import read_table

    members = released_membership(args.release)['domains']['Knowledge Work']
    tasks = dict(GDPVAL_TASKS)
    selection_id = getattr(args, 'selection_id', None)
    if selection_id:
        if selection_id in tasks.values():
            raise ValueError('GDPVal selection must differ from the source and held-out tasks')
        tasks['selection'] = selection_id
    if any(task not in members['test' if role == 'test' else 'train'] for role, task in tasks.items()):
        raise ValueError('GDPVal IDs do not match the official evolution roles')
    rubric = checked(args.rubric, GDPVAL_RUBRIC_SHA256).read_bytes()
    reference = checked(args.reference, GDPVAL_REFERENCE_SHA256).read_bytes()
    rows = read_table(checked(args.table, GDPVAL_TABLE_SHA256),
        columns=['task_id', 'sector', 'occupation', 'prompt', 'reference_files'],
        filters=[('task_id', 'in', list(tasks.values()))]).to_pylist()
    index = {row['task_id']: row for row in rows}
    if len(rows) != len(tasks) or set(index) != set(tasks.values()):
        raise ValueError('Missing or duplicate original knowledge work tasks')
    args.output.mkdir(mode=0o700)
    files = {'General_and_Operations_Managers.json': rubric, 'reference.docx': reference}
    prepared = {'train': [], 'test': []}
    for role, task in tasks.items():
        row = index[task]
        if row['occupation'] != 'General and Operations Managers' or len(row['reference_files']) != (role == 'train'):
            raise ValueError('The frozen rubric or Word references do not match the task')
        row['local_references'] = ['reference.docx'] if role == 'train' else []
        prepared['test' if role == 'test' else 'train'].append(row)
    for role, items in prepared.items():
        files[f'{role}.json'] = (json.dumps(items, ensure_ascii=False) + '\n').encode()
    for name, payload in files.items():
        (args.output / name).write_bytes(payload)
    manifest_file(args.output, {'data_revision': gdp.DATA_REVISION, 'rubric_revision': gdp.RUBRIC_REVISION,
        'table_sha256': GDPVAL_TABLE_SHA256, 'tasks': tasks,
        'files': {name: sha256(data).hexdigest() for name, data in files.items()}})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    for prepare, inputs in ((alfworld, ('games', 'annotations')), (livecode, ('shard', 'grader', 'release')),
                            (gdpval, ('table', 'rubric', 'reference', 'release'))):
        variant = sub.add_parser(prepare.__name__)
        if prepare is gdpval:
            variant.add_argument('--selection-id', help='Reserve a different published training member for native selection')
        variant.set_defaults(prepare=prepare)
        for name in (*inputs, 'output'):
            variant.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    args.prepare(args)


if __name__ == '__main__':
    main()
