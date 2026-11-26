"""Verify the RSE spreadsheet evaluator seam on one public SpreadsheetBench item."""

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import re
import tarfile

from scripts.t1_pjy_live import complete, provider_for
from trustrsi.benchmarks.spreadsheet_grading import digest, load_scorer, local_image, recalc
from trustrsi.cny_budget import CashScope
from trustrsi.deepseek_debug import CHAT_URL, MODEL
from trustrsi.provider import write_json


TASK_ID = '49801'
ARCHIVE_SHA256 = '10ef893dd29cb13ab97143ea787e68cdc9574a13873ab9a54e50b31dc03fc949'
SCORER_SHA256 = '4ae77cee8df01d1f34684fceab972810d696886533d33be2e89373de6b4d3de3'
REVISION = '49b73a94775fb489063f60ca1865e3a650079a79'


def unpack(archive, directory):
    if digest(archive) != ARCHIVE_SHA256:
        raise ValueError('SpreadsheetBench Verified archive hash mismatch')
    directory.mkdir(mode=0o700)
    prefix = 'spreadsheetbench_verified_400'
    with tarfile.open(archive) as bundle:
        rows = json.load(bundle.extractfile(f'{prefix}/dataset.json'))
        (row,) = [record for record in rows if str(record['id']) == TASK_ID]
        for role in ('init', 'golden'):
            name = f'{prefix}/spreadsheet/{TASK_ID}/1_{TASK_ID}_{role}.xlsx'
            (directory / f'{role}.xlsx').write_bytes(bundle.extractfile(name).read())
    if row['answer_position'] != 'C1':
        raise ValueError('The locked public formula task changed')
    return row


def parse_formula(text):
    formula = json.loads(text)['formula']
    left = r'LEFT\(\$?A\$?1,\d{1,2}\)'
    right = r'RIGHT\(\$?A\$?1,\d{1,2}\)'
    value = re.sub(r'\s+', '', formula).upper()
    if not re.fullmatch(fr'=(?:{left}&{right}|CONCAT(?:ENATE)?\({left},{right}\))', value):
        raise ValueError('Only a local LEFT/RIGHT formula for this fixed workbook is supported')
    return value


async def run(args):
    from openpyxl import load_workbook

    root = args.root.resolve()
    root.mkdir(mode=0o700)
    data = root / 'published'
    row = unpack(args.archive, data)
    compare = load_scorer(args.scorer, SCORER_SHA256)
    image = local_image(args.image)

    def check(path, label):
        output = recalc(path, root / label, image)
        match, _ = compare(data / 'golden.xlsx', output, row['instruction_type'], row['answer_position'])
        return {'match': bool(match), 'output_sha256': digest(output)}

    base = {'task_id': TASK_ID, 'dataset': 'SpreadsheetBench Verified public task',
            'scope': 'spreadsheet runtime probe', 'formal': False, 'score': 'hard_restriction',
            'unit': 'one target cell on one published workbook', 'published_archive_sha256': ARCHIVE_SHA256,
            'scorer_sha256': SCORER_SHA256, 'scorer_revision': REVISION, 'image': image,
            'inputs': {path.name: digest(path) for path in sorted(data.glob('*.xlsx'))}}
    base['negative'] = check(data / 'init.xlsx', 'negative')
    base['reference'] = check(data / 'golden.xlsx', 'reference')
    if base['negative']['match'] or not base['reference']['match']:
        raise ValueError('Workbook scoring control failed')
    write_json(root / 'controls.json', base)
    if args.offline:
        return
    scope = CashScope(args.cash_scope, args.scope_id, args.cap_units)
    provider = provider_for(root, 'spreadsheetbench-public-49801', scope)
    prompt = row['instruction'] + '\nReturn a JSON object with one string field named formula.'
    answer = await complete(provider, [{'role': 'system', 'content': 'Return only an Excel formula in JSON. '
         'Use LEFT and RIGHT on cell A1 and concatenate the two halves.'},
        {'role': 'user', 'content': prompt}], 'cell-formula-1', 250, temperature=0,
        response_format={'type': 'json_object'})
    formula = parse_formula(answer.output)
    candidate = root / 'candidate'
    candidate.mkdir(mode=0o700)
    workbook = load_workbook(data / 'init.xlsx')
    workbook.worksheets[0][row['answer_position']] = formula
    submitted = candidate / 'submission.xlsx'
    workbook.save(submitted)
    base.update(model=MODEL, endpoint=CHAT_URL, candidate=check(submitted, 'scored'),
                response_id=answer.messages[0]['id'], request_sha256=sha256(prompt.encode()).hexdigest())
    write_json(root / 'result.json', base)
    write_json(root / 'model-turn.json', answer.messages[0])
    write_json(root / 'official-summary.json', provider.summary())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'archive', 'scorer'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--cash-scope', type=Path)
    parser.add_argument('--scope-id')
    parser.add_argument('--cap-units', type=int)
    args = parser.parse_args()
    if not args.offline and None in (args.cash_scope, args.scope_id, args.cap_units):
        parser.error('Online mode requires an official API cash scope')
    asyncio.run(run(args))
