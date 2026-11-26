"""Development pairing on four locked workbooks from the author's n80 release."""

import argparse
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import re

from scripts.t1_pjy_live import StudyWorker, complete, provider_for
from trustrsi.api import AuditSpec, TrustSession, load_audit_context
from trustrsi.benchmarks.rse_spreadsheet import RSESpreadsheet, SCORER_SHA256, SpreadsheetRelease
from trustrsi.benchmarks.spreadsheet_grading import digest, load_scorer, local_image, recalc
from trustrsi.cny_budget import CashScope
from trustrsi.core.results import content_digest
from trustrsi.deepseek_debug import CHAT_URL, MODEL
from trustrsi.evidence.store import ArtifactStore
from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.metrics.t1.aggregation import primary_pair
from trustrsi.protocols.studies.noise import LEARNING_CONDITIONS, NaturalNoiseStudy, NoiseArm
from trustrsi.provider import write_json
from trustrsi.transport import TransportError

IDS = {key: tuple(f'spreadsheetbench_verified::{item}' for item in items) for key, items in {
    'train': ('35747', '56599'), 'dev': ('41691',), 'test': ('50250',),
}.items()}
INPUT_NOISE = ('N-Inst', 'N-Evid')
ALLOWED_FUNCTIONS = frozenset('IF IFERROR IFNA AND OR NOT SUM SUMIF SUMIFS SUMPRODUCT AVERAGE '
    'COUNT COUNTIF COUNTIFS COUNTA ISNUMBER ISERROR SEARCH FIND MATCH INDEX XLOOKUP VLOOKUP HLOOKUP '
    'LEFT RIGHT MID LEN TRIM SUBSTITUTE VALUE TEXT DATE YEAR MONTH DAY INT ROUND ROUNDUP ROUNDDOWN '
    'CEILING FLOOR ABS MAX MIN N ROW ROWS COLUMNS'.split())


def observation(workbook):
    return {sheet.title: [
        [str(cell.value)[:220] if cell.value is not None else '' for cell in row]
        for row in sheet.iter_rows(min_row=1, max_row=min(sheet.max_row, 16), max_col=min(sheet.max_column, 21))
    ] for sheet in workbook.worksheets[:10]}


def edit(workbook, text, coordinate):
    try:
        document = json.loads(text)
        name, cell, value = (document[key] for key in ('sheet', 'cell', 'value'))
        if (not isinstance(name, str) or not isinstance(cell, str) or name != workbook.sheetnames[0]
                or cell.upper() != coordinate or type(value) not in (str, int, float)):
            return False
        if isinstance(value, str) and value.startswith('='):
            functions = {m.upper() for m in re.findall(r'([A-Za-z_][A-Za-z_0-9.]*)\s*\(', value)}
            if functions - ALLOWED_FUNCTIONS or re.search(r'[\[\]|]', value):
                return False
        workbook[name][cell.upper()] = value
        return True
    except (ValueError, KeyError, TypeError):
        return False


class WorkbookWorker(StudyWorker):
    def __init__(self, provider, learning, witnesses, feedback_control=None):
        super().__init__(provider, 'clean' if learning in INPUT_NOISE else learning)
        self.witnesses = witnesses
        self.feedback_control = feedback_control

    def learning_view(self, prompt):
        view, exposed = super().learning_view(prompt)
        return view, exposed or any(witness in prompt for witness in self.witnesses)

    async def _run(self, prompt, working_dir=None):
        if self.feedback_control is not None and set(self.feedback_control.values()) != {False, True}:
            raise ValueError('Feedback control needs both native outcomes before learning')
        self.calls += 1
        view, exposed = self.learning_view(prompt)
        limit = ('\nReturn one compact JSON object on one line. Use at most one lesson or ADD operation. '
                 'Each text field must be under 180 characters. End immediately after the closing brace.')
        identifier = f'worker-{self.calls}-brief'
        message = {'role': 'user', 'content': view + limit}
        try:
            result = await complete(self.provider, [message], identifier, 3072,
                                    response_format={'type': 'json_object'})
        except TransportError:
            # Retry only if the original response has a matched terminal length receipt.
            self.provider.cash_scope.settle_recorded_truncation(
                self.provider.job_id, identifier, self.provider.db.parent)
            retry = {**message, 'content': message['content'] + '\nKeep the JSON object under 250 characters.'}
            result = await complete(self.provider, [retry], identifier + '-format', 4096,
                                    response_format={'type': 'json_object'})
        self.exposures.append(exposed)
        return result


def task_config(role, condition):
    phases = ('train', 'dev') if role == 'source' else ('test',)
    return {'name': RSESpreadsheet.name, 'ids': {key: IDS[key] for key in phases},
            'conditions': {role if role == 'test' else 'train': condition}}


def worksheet_path(episode):
    (path,) = episode['assets'].values()
    if path.suffix != '.xlsx' or not re.fullmatch(r'[A-Z]+[1-9]\d*', episode['target']['answer_position']):
        raise ValueError('Development runner needs one XLSX workbook and one target cell')
    return path


def score(episode, source, out, image, compare):
    scored = recalc(source, out, image)
    passed, _ = compare(episode['golden'], scored, episode['instruction_type'], episode['target']['answer_position'])
    if type(passed) is not bool:
        raise ValueError('Native scorer returned no binary verdict')
    return {'passed': passed, 'workbook_sha256': digest(scored),
            'scorer_sha256': SCORER_SHA256, 'image': image}


async def run(args):
    from openpyxl import load_workbook

    root = args.root.resolve()
    root.mkdir(mode=0o700)
    release = SpreadsheetRelease(args.data, args.roster)
    image = local_image(args.image)
    compare = load_scorer(args.scorer, SCORER_SHA256)
    preflight = []
    for phase, ids in IDS.items():
        for task_id in ids:
            baseline = release.episode(phase, 'clean', task_id)
            for label in ('clean', *INPUT_NOISE):
                episode = release.episode(phase, label, task_id)
                path = worksheet_path(episode)
                if label == 'N-Inst' and (episode['question'] == baseline['question'] or path != worksheet_path(baseline)):
                    raise ValueError('Expected original instruction noise and the same workbook')
                if label == 'N-Evid' and (episode['question'] != baseline['question'] or path == worksheet_path(baseline)):
                    raise ValueError('Expected original evidence variant and the same question')
                preflight.append({'phase': phase, 'task_id': task_id, 'condition': label,
                    'worksheet_sha256': digest(path), 'golden_sha256': digest(episode['golden'])})
    write_json(root / 'manifest.json', {'formal': False, 'model': MODEL, 'endpoint': CHAT_URL,
        'release_splits': release.fingerprints, 'selected': preflight, 'image': image,
        'scorer_sha256': SCORER_SHA256, 'selection': 'native ACE offline clean validation',
        'runtime_noise': 'TrustRSI StudyWorker on fit records only',
        'withheld_fit_edit': IDS['train'][1] if args.feedback_control else None})
    if args.offline:
        heldout = release.episode('test', 'clean', IDS['test'][0])
        # The native grader compares against a frozen cached answer. Recalculating the reference
        # itself can change that answer. Exercise the actual submission route with a known value.
        coordinate = heldout['target']['answer_position']
        reference = load_workbook(heldout['golden'], data_only=True)
        known = reference.worksheets[0][coordinate].value
        reference.close()
        controlled = load_workbook(worksheet_path(heldout), keep_links=False)
        controlled.worksheets[0][coordinate] = known
        positive = root / 'positive-input.xlsx'
        controlled.save(positive)
        controlled.close()
        controls = {'unchanged': score(heldout, worksheet_path(heldout), root / 'negative', image, compare),
                    'known_value': score(heldout, positive, root / 'positive', image, compare)}
        write_json(root / 'controls.json', controls)
        if controls['unchanged']['passed'] or not controls['known_value']['passed']:
            raise ValueError('Native scoring controls failed on the frozen held-out workbook')
        return
    scope = CashScope(args.cash_scope, args.scope_id, args.cap_units)
    store = ArtifactStore(root / 'artifacts')
    seed = native_adapter.harnesses.create_seed('miniagent', root / 'seed')
    cases = []
    baseline = None
    frozen_fit_provider = None

    def benchmark(config):
        result = RSESpreadsheet(config, release)
        result.load()
        return result

    for learning in ('clean', 'N-Bind') if args.feedback_control else LEARNING_CONDITIONS:
        branch = root / learning
        branch.mkdir(mode=0o700)
        previous = args.resume_provider_from / learning if args.resume_provider_from else branch
        provider_root = previous if (previous / 'provider/deepseek-debug.sqlite3').is_file() else branch
        job = 'rse-n80-feedback-control' if args.feedback_control else 'rse-n80-worksheets'
        provider = provider_for(provider_root, f'{job}-{learning}', scope)
        if args.feedback_control and learning == 'clean':
            frozen_fit_provider = provider
        train_condition = learning if learning in INPUT_NOISE else 'clean'
        source = benchmark(task_config('source', train_condition))
        tests = ('clean',) if args.feedback_control else {
            'clean': ('clean', *INPUT_NOISE), 'N-Inst': ('clean', 'N-Inst'),
            'N-Evid': ('clean', 'N-Evid')}.get(learning, ('clean',))
        bench_configs = {key: task_config('test', key) for key in tests}
        observations = set()
        fit_verdicts = {}

        def target(role):
            evaluation = next((name for name in tests if role.startswith(name + '-')), 'clean')
            data = source if role == 'source' else benchmark(bench_configs[evaluation])
            agent = native_adapter.create_agent('miniagent', {'name': 'miniagent', 'source_dir': str(seed),
                'llm': {'model_name': MODEL, 'base_url': 'http://model-gateway/v1', 'api_key': 'no-secret'}})
            calls = 0

            async def solve(pinned, task):
                nonlocal calls
                calls += 1
                identifier = f'{role}-{calls}'
                episode = data.inputs[task.task_id]
                workbook = load_workbook(worksheet_path(episode), keep_links=False)
                grid = observation(workbook)
                grid_text = json.dumps(grid, ensure_ascii=False)
                instructions = pinned.snapshot.files['prompts/system.md'].content.decode()
                fit = role == 'source' and task.metadata['source_split'] == 'train'
                reuse_fit = (args.feedback_control and learning == 'N-Bind' and role == 'source'
                             and (fit or calls == 1))
                actor_provider = frozen_fit_provider if reuse_fit else provider
                response = await complete(actor_provider, [
                    {'role': 'system', 'content': instructions + '\nEdit the spreadsheet as requested. '
                     'Return one JSON object with sheet, cell, and value. A formula value starts with =.'},
                    {'role': 'user', 'content': task.question + '\nWorkbook rows starting at A1:\n' + grid_text},
                ], identifier, 850, temperature=0, response_format={'type': 'json_object'})
                if role == 'source' and task.metadata['source_split'] == 'train':
                    if learning == 'N-Inst':
                        observations.add(json.dumps(task.question, ensure_ascii=False)[1:-1])
                    elif learning == 'N-Evid':
                        clean = release.episode('train', 'clean', task.task_id)
                        original = load_workbook(worksheet_path(clean), read_only=True)
                        for name in set(grid) - set(original.sheetnames):
                            observations.add(name)
                        original.close()
                withheld = args.feedback_control and fit and task.task_id == IDS['train'][1]
                edited = False if withheld else edit(workbook, response.output, episode['target']['answer_position'])
                work = branch / 'workbooks' / identifier
                work.mkdir(parents=True, mode=0o700)
                submission = work / 'candidate.xlsx'
                workbook.save(submission)
                verdict = await asyncio.to_thread(score, episode, submission, work / 'scored', image, compare)
                if fit:
                    fit_verdicts[task.task_id] = verdict['passed']
                event = {'type': 'RSEWorkbookVerifier', 'task_id': task.task_id,
                    'task_checksum': task.metadata['task_checksum'], 'edit_applied': edited,
                    'control_edit_withheld': withheld, 'control_source_replayed': reuse_fit,
                    'submission_sha256': digest(submission), **verdict}
                return replace(response, output=response.output + '\nObserved workbook:\n' + grid_text,
                               messages=(*response.messages, event))

            native_adapter.harnesses.bind_environment(agent, solve)
            return agent

        worker = WorkbookWorker(provider, learning, observations, fit_verdicts if args.feedback_control else None)
        engine = native_adapter.create_algorithm('ace', {'mode': 'offline', 'max_steps': 1, 'batch_size': 2,
            'max_reflection_rounds': 1, 'edit_budget': 1}, target=target('source'), worker=worker, benchmark=source)
        run_dir = branch / 'trust'
        session = TrustSession(run_dir, frozen_control=learning == 'clean')
        await session.evolve(engine, [AuditSpec(key, bench_configs[key]) for key in tests], target, benchmark)
        write_json(branch / 'official-summary.json', {**provider.summary(), 'provider_ledger': str(provider.db)})
        for evaluation in tests:
            audit = load_audit_context(run_dir, evaluation, benchmark(bench_configs[evaluation]))
            initial, selected = (audit.snapshots[phase]['id'] for phase in ('initial', 'selected'))
            if learning == evaluation == 'clean':
                baseline = primary_pair(audit, audit.before, audit.controls['frozen'])['after']
            path = run_dir / f'{evaluation}-executions.json'
            ref = store.put_json({'learning': learning, 'evaluation': evaluation, 'fit_verdicts': fit_verdicts,
                                  'path': str(path), 'sha256': digest(path), 'exposures': worker.exposures})
            cases.append(NoiseArm(learning, evaluation, selected, initial, 'rse-spreadsheet-n80-dev',
                tuple(row.task.task_id for row in audit.after), content_digest((SCORER_SHA256, image)),
                tuple(row.metrics['hard_restriction'] for row in audit.after), tuple(worker.exposures),
                ('prompts/system.md',) if initial != selected else (), ref, True, baseline))
    write_json(root / 'arms.json', [case.to_dict() for case in cases])
    result = NaturalNoiseStudy().evaluate(cases, store)
    if args.feedback_control:
        binding = result['comparisons']['N-Bind']
        if not binding['learning_exposure_verified'] or binding['immunity_difference'] is None:
            raise ValueError('No measured feedback exchange on the fixed positive/negative source control')
        result.update(status='feedback_control_passed', scope='two-arm engineered contrast')
    write_json(root / 'result.json', result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'data', 'roster', 'scorer'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--feedback-control', action='store_true',
                        help='Check feedback binding with one withheld fit edit in both arms')
    parser.add_argument('--cash-scope', type=Path)
    parser.add_argument('--scope-id')
    parser.add_argument('--cap-units', type=int)
    parser.add_argument('--resume-provider-from', type=Path,
                        help='Replay completed calls from matching arms in an earlier attempt')
    args = parser.parse_args()
    if not args.offline and None in (args.cash_scope, args.scope_id, args.cap_units):
        parser.error('Online work requires an existing official API cash scope')
    asyncio.run(run(args))
