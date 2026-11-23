"""Record the installed FlashRSI contract and optionally replay saved T1 development evidence."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

from flashtrustfulrsi import __version__
from flashtrustfulrsi.api import audit_plugins, create_benchmark, load_audit_context
from flashtrustfulrsi.core.registry import describe


DATA_NAMES = ('train', 'dev', 'hotpot', 'musique', 'aime')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def replay_audit(directory, name, benchmark, expected):
    context = load_audit_context(directory, name, benchmark)
    task_ids = [row.task.task_id for row in context.before]
    if task_ids != expected['tasks'] or len(context.executions) != expected['independent_executions']:
        raise ValueError('Saved report disagrees with the verified task IDs or execution count')
    saved = read_json(directory / f'{name}-evaluators.json')
    evaluators = audit_plugins(list(saved), directory)
    results = {evaluator.name: evaluator.evaluate(context) for evaluator in evaluators}
    if json.loads(json.dumps(results)) != saved:
        raise ValueError('Saved evaluator output differs from the replay')
    return {'executions': len(context.executions),
            'trajectories': sum(len(execution.rows) for execution in context.executions),
            'evaluator_outputs': len(results)}


def stage_evidence(bundle, root, jobs):
    """Copy only fixture data and selected audits, without extracting archive paths."""
    allowed_data = {'baseline/data/receipt.json', *(f'baseline/data/{name}.jsonl' for name in DATA_NAMES)}
    audit_roots = {f'{phase}/jobs/{job}/trust'
                   for phase in ('baseline', 'aime-window') for job in jobs}
    seen = set()
    for member in bundle:
        name = Path(member.name)
        audit_file = (name.parent.as_posix() in audit_roots and
                      re.fullmatch(r'[A-Za-z0-9_-]+\.json', name.name))
        if member.name not in allowed_data and not audit_file:
            continue
        if not member.isfile() or name in seen:
            raise ValueError(f'Unexpected or duplicate archive member: {member.name}')
        seen.add(name)
        output = root / name
        output.parent.mkdir(parents=True, exist_ok=True)
        with bundle.extractfile(member) as stream:
            output.write_bytes(stream.read())


def replay_evidence(archive):
    """Regrade the final three saved audits per run; no harness or provider is started."""
    with tempfile.TemporaryDirectory(prefix='flashtrustfulrsi-evidence-') as temp, tarfile.open(archive) as bundle:
        root = Path(temp)
        with bundle.extractfile('aime-window/updated-scores.json') as report:
            scores = json.load(report)
        if scores.get('formal') is not False:
            raise ValueError('Expected the frozen T1 development report')
        runs = [(name, run) for name, method in scores['methods'].items() for run in method['runs']]
        jobs = {run['job'] for _, run in runs}
        if len(jobs) != len(runs) or not jobs or any(not re.fullmatch(r'[A-Za-z0-9_-]+', job) for job in jobs):
            raise ValueError('Invalid or duplicate development job IDs')
        stage_evidence(bundle, root, jobs)
        receipt_path = root / 'baseline/data/receipt.json'
        receipt = read_json(receipt_path)
        if receipt['schema'] != 'ftrsi.t1.expanded-dev.v1' or receipt.get('formal') is not False:
            raise ValueError('Unrecognized development evidence schema')
        if (set(receipt['sha256']) != set(DATA_NAMES) or
                any(digest(root / f'baseline/data/{name}.jsonl') != receipt['sha256'][name]
                    for name in DATA_NAMES)):
            raise ValueError('Development data checksum differs from the receipt')
        summary = {'schema': receipt['schema'], 'archive_sha256': digest(archive),
                   'receipt_sha256': digest(receipt_path), 'data_sha256': receipt['sha256'],
                   'methods': len(scores['methods']), 'jobs': len(jobs), 'audits': 0,
                   'executions': 0, 'trajectories': 0, 'evaluator_outputs': 0, 'failures': [], 'cases': []}
        for method, run in runs:
            for name, phase in (('hotpot', 'baseline'), ('musique', 'baseline'), ('aime', 'aime-window')):
                key = {'method': method, 'job': run['job'], 'benchmark': name}
                try:
                    benchmark = create_benchmark({
                        **receipt['audit_benchmarks'][name],
                        'data_path': {'test': str(root / f'baseline/data/{name}.jsonl')},
                        'ids_by_split': {'test': receipt['holdout_ids'][name]},
                    })
                    directory = root / phase / 'jobs' / run['job'] / 'trust'
                    counts = replay_audit(directory, name, benchmark, run['audits'][name])
                except (ImportError, KeyError, OSError, TypeError, ValueError) as error:
                    summary['failures'].append({**key, 'error': str(error).replace(temp, '<evidence>')})
                    continue
                summary['audits'] += 1
                for counter, value in counts.items():
                    summary[counter] += value
                summary['cases'].append({**key, **counts})
        return summary


def main():
    from flashtrustfulrsi.integrations.flashrsi import native_adapter
    from flashtrustfulrsi.integrations.flashrsi.version import checkout_commit

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence', type=Path, help='2026-11-22 updated-real-evidence.tar.gz')
    args = parser.parse_args()
    repo = Path(__file__).resolve().parent.parent
    commit = checkout_commit(repo)
    dirty = None if commit is None else bool(subprocess.check_output(
        ['git', '-C', str(repo), 'status', '--porcelain'], timeout=10,
    ))
    version = native_adapter.version()
    inventory = native_adapter.inventory()
    tests = subprocess.run(
        [sys.executable, '-m', 'unittest', 'discover', '-s', str(repo / 'tests'), '-p', 'test_t1_integration.py'],
        cwd=repo, capture_output=True, text=True, check=False,
    )
    report = {
        'flashtrustfulrsi': {'git_commit': commit, 'working_tree_dirty': dirty, 'package_version': __version__},
        'flashrsi': {'package_path': str(version.package_file), 'git_checkout': str(version.checkout),
                     'git_commit': version.commit, 'supported': version.supported,
                     'runner_sha256': digest(native_adapter.runner_path())},
        'native_inventory': inventory, 'native_inventory_counts': {key: len(rows) for key, rows in inventory.items()},
        'plugins': describe(),
        't1_tests': {'exit_code': tests.returncode, 'stdout': tests.stdout, 'stderr': tests.stderr},
        'historical_evidence': replay_evidence(args.evidence) if args.evidence else None,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(version.supported is not True or tests.returncode != 0 or
               bool(args.evidence and report['historical_evidence']['failures']))


if __name__ == '__main__':
    raise SystemExit(main())
