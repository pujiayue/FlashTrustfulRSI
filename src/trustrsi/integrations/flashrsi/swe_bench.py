"""Use FlashRSI's host-side SWE verifier with a scoped external patch producer."""

from dataclasses import replace


def verifier_revision():
    from flashrsi.integrations import _swe_grade

    _swe_grade.check()
    return _swe_grade.REVISION


async def frozen_source(task, location, expected_image):
    from flashrsi.integrations._docker import _docker

    image = (await _docker('image', 'inspect', '--format', '{{.Id}}', task.env, timeout=15)).stdout.strip()
    if image != expected_image:
        raise ValueError('The local SWE-bench image is not the pinned official image config')
    result = await _docker('run', '--rm', '--pull=never', '--network=none', '--read-only',
        '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=64',
        '--memory=384m', '--cpus=1', '--entrypoint', 'git', image, '-c', 'safe.directory=/testbed',
        '-C', '/testbed', 'show', f'{task.metadata["base_commit"]}:{location}', timeout=30)
    return image, result.stdout


async def score_patch(pinned, benchmark, task, response, patch, image, *, timeout):
    from flashrsi.benchmarks.swe_bench import _checksum
    from flashrsi.integrations.swe_bench import _evaluate
    from trustrsi.benchmarks.subset import FixedSubset

    if not any(task in tasks for tasks in benchmark.load().values()):
        raise ValueError('SWE patch scoring requires a task in the selected split')
    native = benchmark._benchmark if isinstance(benchmark, FixedSubset) else benchmark
    row = native._rows_by_id[task.task_id]
    if native._tasks_by_id.get(task.task_id) != task or _checksum(row) != task.metadata['task_checksum']:
        raise ValueError('SWE patch scoring requires the original loaded benchmark task')
    event = {'type': 'SWEBenchPatch', 'task_id': task.task_id, 'snapshot_id': pinned.snapshot.id,
             'task_checksum': task.metadata['task_checksum'], 'base_commit': task.metadata['base_commit'],
             'image_id': image, 'model_patch': patch}
    candidate = replace(response, messages=(*response.messages, event))
    verdict = await _evaluate(pinned, task, candidate, row, {'evaluation_timeout': timeout, 'cleanup_grace': 30})
    if verdict.status != 'finished':
        raise RuntimeError(verdict.error_message)
    return verdict
