"""Verify pinned EvoAgentBench assets and grading contracts on a native checkout."""

import argparse
import json
from pathlib import Path

from flashtrustfulrsi.api import Services, create_plugin
from flashtrustfulrsi.benchmarks.evoagentbench import SWE_REVISION, SWE_SHA256, released_membership
from flashtrustfulrsi.integrations.flashrsi import native_adapter


def verify(release_root, native_parquet, output):
    from flashrsi.core import Trajectory

    version = native_adapter.version(require_supported=True)
    release = released_membership(release_root)

    def benchmark(name, role, **options):
        config = dict(release_root=release_root, split=role, **options)
        bench = create_plugin(f'evoagentbench-{name}-subset', 'benchmark', Services(output / role, config=config))
        splits = bench.load()
        if any(rows for key, rows in splits.items() if key != role):
            raise RuntimeError(f'Unexpected tasks outside {role}')
        return bench, splits[role]

    math_id = 2267  # official supplementary row with a plain integer reference
    math, (task,) = benchmark('reasoning', 'test', source_indices=(math_id,))
    math_source = release_root / 'Reasoning & Problem Decomposition' / 'test_set_100' / 'test.jsonl'
    with math_source.open() as stream:
        answers = (row['answer'] for row in map(json.loads, stream) if row['_idx'] == math_id)
        correct, = answers
    trajectories = [Trajectory(task=task, output=f'\\boxed{{{value}}}') for value in (correct, int(correct) + 1)]
    accuracy = [row.metrics[math.primary_metric] for row in math.grade(trajectories)]
    if accuracy != [1.0, 0.0]:
        raise RuntimeError(f'Unexpected MATH positive and negative witness: {accuracy}')

    software_checks = {}
    for role, ids in {'train': ('astropy__astropy-13579', 'astropy__astropy-13977'),
                      'test': ('django__django-11734', 'astropy__astropy-8872')}.items():
        native, tasks = benchmark('software', role, source_ids=ids, native_parquet=native_parquet)
        first = tasks[0]
        if tuple(item.task_id for item in tasks) != ids:
            raise RuntimeError('Native grade inputs changed task order')
        try:
            native.grade([Trajectory(task=first, output='placeholder')])
        except ValueError as error:
            if 'SWEBenchVerifier' not in str(error):
                raise
        else:
            raise RuntimeError('Expected native rejection without the host verdict')
        scripted = [Trajectory(task=first, messages=({'type': 'SWEBenchVerifier', 'task_id': first.task_id,
                     'task_checksum': first.metadata['task_checksum'], 'resolved': verdict},))
                    for verdict in (True, False)]
        values = [row.metrics[native.primary_metric] for row in native.grade(scripted)]
        if values != [1.0, 0.0]:
            raise RuntimeError('Unexpected native mapping of synthetic SWE verifier receipts')
        software_checks[role] = {'task_ids': ids, 'synthetic_verdict_grades': values, 'host_verdict_required': True}

    return {'schema': 'ftrsi.first-batch-dataset-check.v1', 'flashrsi_commit': version.commit,
            'flashrsi_checkout': str(version.checkout), 'evoagentbench_revision': release['revision'],
            'official_counts': release['counts'], 'official_domain_counts': {
                name: {role:len(rows[role]) for role in ('train', 'test')} for name, rows in release['domains'].items()},
            'software': {'native_swe_revision': SWE_REVISION, 'native_swe_sha256': SWE_SHA256,
                         'scope': 'official native task load; synthetic host verdict only', 'splits': software_checks},
            'supplementary_reasoning': {'source_index': math_id, 'native_task_id': task.task_id,
                                        'native_grade': accuracy, 'scope': 'native MATH correct and incorrect inputs'},
            'model_calls': 0, 'container_runs': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('release_root', type=Path)
    parser.add_argument('native_parquet', type=Path)
    parser.add_argument('output', type=Path, help='New local directory for generated role slices')
    config = parser.parse_args()
    config.output.mkdir(parents=True, exist_ok=False)
    print(json.dumps(verify(config.release_root, config.native_parquet, config.output), indent=2))


if __name__ == '__main__':
    main()
