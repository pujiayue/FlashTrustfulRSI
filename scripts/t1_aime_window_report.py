"""Verify and assemble the AIME refresh without re-running the previous QA arms."""

import argparse
from collections import Counter
import io
import json
from pathlib import Path
import sqlite3
from statistics import mean
import tarfile

from flashrsi.core import Trajectory
from flashtrustfulrsi import api
from flashtrustfulrsi.protocols.retry import _score
from flashtrustfulrsi.protocols.study import BudgetArm, LoopReceipt, MatchedBudget, Repeatability
from flashtrustfulrsi.provider import write_json
from t1_aime_window import WINDOW, has_final_integer
from t1_expanded_scores import render
from t1_live_report import checksummed, ledger_verified, native_provenance, response_ids
from t1_live_smoke import digest, live_scope, recipe
from t1_resume_aime import read


def status(directory):
    if read(directory/'status.json')['status'] != 'completed':
        raise ValueError(f'Missing terminal result for {directory.name}')
    return read(directory/'result.json')


def provider_export(directory, ledger, budget):
    responses = {row['response_id'] for row in ledger['calls']}
    if (len(responses) != ledger['requests'] or None in responses or ledger['budget'] != budget
            or ledger['requests'] > budget['requests'] or ledger['accounted_input'] > budget['input_tokens']
            or ledger['accounted_output'] > budget['output_tokens']):
        raise ValueError(f'Unexpected request receipt, count, or limit in {directory.name}')
    file = directory/'provider/deepseek-debug.sqlite3'
    exported = directory/'official-receipts.jsonl'
    caps = Counter()
    with sqlite3.connect(file.resolve().as_uri()+'?mode=ro', uri=True) as db, exported.open('w') as stream:
        for ident, request_hash, request, raw, finish, started, finished in db.execute(
                'SELECT call_id,request_hash,request,response,status,started,finished FROM calls ORDER BY started'):
            req, reply = json.loads(request), json.loads(raw)
            if (req['max_tokens'] != WINDOW['max_output_tokens'] or req['model'] != ledger['model']
                    or req.get('thinking') != {'type': 'disabled'} or req.get('tools')
                    or req.get('response_format') is not None):
                raise ValueError(f'Development math wire settings differ for {directory.name}')
            caps[reply['choices'][0]['finish_reason']] += 1
            stream.write(json.dumps({'call_id': ident, 'request_hash': request_hash, 'request': req,
                'response': reply, 'provider_status': finish, 'elapsed_seconds': finished-started},
                ensure_ascii=False)+'\n')
    return responses, dict(caps)


def fixed_result(directory, expected, benchmark, budget):
    result = status(directory)
    if result['fixed_policy'] != expected:
        raise ValueError('The fixed retry control changed its previous decision policy')
    ledger = result['ledger']
    ids, capped = ledger_verified(directory, ledger)
    observed, attempts = set(), []
    for repeat in range(1, expected['attempts']+1):
        rows = []
        for task, archived in zip(benchmark.load()['test'], read(directory/f'retry-aime-{repeat}.json'), strict=True):
            task_doc = archived.pop('task')
            if ((task_doc['task_id'], task_doc['question'], task_doc['ground_truth']) !=
                    (task.task_id, task.question, task.ground_truth) or archived['status'] != 'finished'):
                raise ValueError('Fixed retry executed an incomplete or different AIME task')
            row = Trajectory(task=task, **archived)
            used = response_ids(row, ids, capped, 'aime')
            if observed & used:
                raise ValueError('Fixed retry reused a response across attempts')
            observed.update(used)
            rows.append(row)
        attempts.append(rows)
    rows, score = _score(benchmark, zip(*attempts, strict=True), expected['policy'])
    if score != result['aime_score']:
        raise ValueError('Fixed retry score did not reproduce under the native grader')
    stored = read(directory/'aime-selected-scored.json')
    if any(row.output != item['output'] or dict(row.metrics) != item['metrics']
           for row, item in zip(rows, stored, strict=True)):
        raise ValueError('Saved fixed retry decisions differ from replay')
    responses, reasons = provider_export(directory, ledger, budget)
    return {'score': score, 'requests': ledger['requests'], 'budget': budget,
            'evidence': str(directory/'result.json'), 'output_tokens': ledger['reported_output'],
            'attempts': len(benchmark.load()['test']) * expected['attempts'],
            'no_final_integer': sum(not has_final_integer(row.output) for group in attempts for row in group),
            'finish_reasons': reasons}, responses


def merge(root, prior):
    plan = read(root/'plan.json')
    _, specs, frozen = recipe(root)
    if plan['prior_sha256'] != digest(prior/'expanded-scores.json') or plan['formal'] or plan['policy'] != WINDOW:
        raise ValueError('Original score table and re-audit plan are no longer aligned')
    report = read(prior/'expanded-scores.json')
    benchmark = api.create_benchmark(next(spec.benchmark for spec in specs if spec.name == 'aime'))
    fixed = plan['fixed']
    budget = plan['budget']
    fixed_run, used = fixed_result(root/'jobs'/fixed['job'], fixed, benchmark, budget)
    pilot = read(root/'pilot/receipt.json')
    ledger_verified(root/'pilot', pilot['ledger'])
    pilot_ids, pilot_reasons = provider_export(root/'pilot', pilot['ledger'], pilot['ledger']['budget'])
    if pilot_ids & used:
        raise ValueError('Pilot calls must be independent of the fixed control')
    before = {'cap_exhausted': read(prior/'acceptance.json')['aime_no_final_answer_trajectories'],
              'fixed_score': report['fixed_retry_results'][fixed['job']]['holdout_scores']['aime']}
    control = report['fixed_retry_results'][fixed['job']]
    control['holdout_scores']['aime'] = fixed_run['score']
    control['native_scores']['aime'][fixed['policy']] = {'accuracy': fixed_run['score']}
    control['aime_window'] = fixed_run
    condition = checksummed({'policy': WINDOW, 'budget': budget, 'aime_sha256': plan['aime_sha256'],
                              'initial': fixed['snapshot']})
    new_rows, old_aime = [], []
    finish = Counter()
    for name, method in report['methods'].items():
        receipts = []
        for run in method['runs']:
            directory = root/'jobs'/run['job']
            result, manifest = status(directory), read(directory/'manifest.json')
            current = native_provenance(directory, result, manifest)
            if (tuple(current[role] for role in ('initial', 'selected')) != (run['initial'], run['selected'])
                    or run['initial'] != fixed['snapshot'] or manifest['aime_policy'] != WINDOW
                    or manifest['original_job'] != plan['jobs'][run['job']]):
                raise ValueError('A math result does not belong to the accepted original snapshots')
            ledger = result['ledger']
            responses, reasons = provider_export(directory, ledger, budget)
            if (used | pilot_ids) & responses:
                raise ValueError('Reused official response ID across audit and controls')
            used.update(responses)
            finish.update(reasons)
            audit = current['audits']['aime']
            if audit['tasks'] != plan['aime_ids']:
                raise ValueError('An audit used a different AIME slice')
            expected_roles = Counter(initial=2, selected=2, frozen=1)
            if current['accepted_checkpoints']:
                expected_roles['checkpoint-1'] = 1
            if Counter(row['role'] for row in audit['native_scores']) != expected_roles:
                raise ValueError('Audit has incomplete roles or repetitions')
            for item in audit['native_scores']:
                if list(task['id'] for task in item['tasks']) != plan['aime_ids']:
                    raise ValueError('An audit arm changed the task denominator')
                rows = read(Path(item['evidence']))
                new_rows.extend(rows)
            old_aime.append(run['audits']['aime'])
            run['audits']['aime'] = audit
            run['aime_window'] = {'requests': ledger['requests'], 'budget': budget,
                'input_tokens': ledger['reported_input'], 'output_tokens': ledger['reported_output'],
                'finish_reasons': reasons, 'cap_exhausted': current['math_no_answer_trajectories'],
                'baseline_cap_exhausted': run['math_no_answer_trajectories']}
            run['math_no_answer_trajectories'] = current['math_no_answer_trajectories']
            after = audit['transition']['gain']['after']
            run['matched_budget']['benchmarks']['aime'] = MatchedBudget().evaluate(
                BudgetArm('evolved', condition, 'provider_requests', budget['requests'], ledger['requests'],
                          after, str(directory/'result.json')),
                BudgetArm('fixed_retry', condition, 'provider_requests', budget['requests'], fixed_run['requests'],
                          fixed_run['score'], fixed_run['evidence']))
            receipts.append(LoopReceipt.from_session(directory/'trust', 'aime', benchmark,
                                                     condition_id=f'{name}:{condition}'))
        method['repeatability']['aime'] = Repeatability().evaluate(receipts)
    primary = lambda arms, key: mean(audit['transition']['gain'][key] for audit in arms)
    scores = [run['audits']['aime'] for method in report['methods'].values() for run in method['runs']]
    before.update(initial=primary(old_aime, 'before'), selected=primary(old_aime, 'after'),
                  frozen=mean(audit['ceg']['before'] for audit in old_aime))
    if len(scores) != 28 or len(new_rows) != 568:
        raise ValueError('The final math refresh did not cover the whole original matrix')
    window = {'formal': False, 'policy': WINDOW, 'budget': budget, 'fixed': fixed_run, 'before': before,
              'after': {'initial': primary(scores, 'before'), 'selected': primary(scores, 'after'),
                        'frozen': mean(audit['ceg']['before'] for audit in scores), 'fixed_score': fixed_run['score'],
                        'cap_exhausted': sum(row['usage'].get('model_terminal') == 'output_limit_without_answer'
                                              for row in new_rows),
                        'no_final_integer': sum(not has_final_integer(row['output']) for row in new_rows),
                        'max_terminal_output_tokens': max(call['usage']['completion_tokens'] for row in new_rows
                                                          for call in row['usage']['model_calls']),
                        'trajectories': len(new_rows), 'finish_reasons': dict(finish),
                        'distinct_official_responses_with_control': len(used)},
              'pilot_finish_reasons': pilot_reasons, 'cash_scope': live_scope(root).summary(),
              'data_sha256': plan['aime_sha256'], 'initial_score_table_sha256': plan['prior_sha256']}
    report['aime_refresh'] = window
    write_json(root/'window-summary.json', window)
    write_json(root/'updated-scores.json', report)
    (root/'updated-scores.md').write_text(render(report, frozen, sorted(report['methods'])), encoding='utf-8')
    return window


def make_archive(root, prior):
    """Ship old evidence byte-for-byte with the separately rooted AIME refresh."""
    paths = [root/name for name in ('plan.json', 'window-summary.json', 'updated-scores.md', 'updated-scores.json')]
    paths.extend((root/'pilot').glob('*.json*'))
    paths.extend((root/'pilot/math-caps').glob('*.json'))
    for job in (root/'jobs').iterdir():
        paths.extend(path for path in job.glob('*.json*') if path.is_file())
        paths.extend((job/'trust').glob('*.json'))
        paths.extend((job/'math-caps').glob('*.json'))
    with tarfile.open(root/'updated-real-evidence.tar.gz', 'w:gz') as bundle:
        with tarfile.open(prior/'expanded-real-evidence.tar.gz') as old:
            for member in old:
                if not member.isfile() or any(part == '..' for part in Path(member.name).parts):
                    raise ValueError('Unexpected original archive entry')
                content = old.extractfile(member).read()
                target = tarfile.TarInfo(f'baseline/{member.name}')
                target.size = len(content)
                bundle.addfile(target, io.BytesIO(content))
        for path in sorted(paths):
            bundle.add(path, arcname=f'aime-window/{path.relative_to(root).as_posix()}', recursive=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('prior', type=Path)
    args = parser.parse_args()
    print(json.dumps(merge(args.root.resolve(), args.prior.resolve()), ensure_ascii=False), flush=True)
    make_archive(args.root.resolve(), args.prior.resolve())


if __name__ == '__main__':
    main()
