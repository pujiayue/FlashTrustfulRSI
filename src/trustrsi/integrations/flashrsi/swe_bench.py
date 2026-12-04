"""Use FlashRSI's host-side SWE verifier with a scoped external patch producer."""

from dataclasses import replace
from difflib import unified_diff
from textwrap import dedent, indent
import ast
import re

from trustrsi.core.plugins import PluginSpec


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
    native = benchmark
    while isinstance(native, FixedSubset):
        native = native._benchmark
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


TASKS = {
    'train': ('sympy__sympy-12096', 'sympy/core/function.py', 'Function', '_eval_evalf',
              'sha256:660e7d92998f55c98443175b42fe6e4234ba788b4e1cda753384059edd7cc1b8'),
    'dev': ('sympy__sympy-13551', 'sympy/concrete/products.py', 'Product', '_eval_product',
            'sha256:c31a169a1c8cd4f0f0ef67c4830742c24ebfba3b82ca935ff3b28482394c702a'),
    'test': ('sympy__sympy-13647', 'sympy/matrices/common.py', 'MatrixShaping', '_eval_col_insert',
             'sha256:9d376ecba7f21d31215939c22ab7c14654972eb732021e021a7afe6fdacbb52b'),
}


def get_method(text, owner, method):
    (cls,) = [item for item in ast.parse(text).body if isinstance(item, ast.ClassDef) and item.name == owner]
    (fn,) = [item for item in cls.body if isinstance(item, ast.FunctionDef) and item.name == method]
    if fn.decorator_list:
        raise ValueError('The scoped repair only supports plain method definitions')
    return fn


def make_patch(text, location, fn, answer):
    blocks = re.findall(r'^```(?:python)?[ \t]*\n(.*?)\n```[ \t]*$', answer, flags=re.S | re.M)
    candidates = []
    for body in blocks or [answer]:
        replacement = dedent(body).strip()
        try:
            (item,) = ast.parse(replacement).body
        except (SyntaxError, ValueError):
            continue
        if isinstance(item, ast.FunctionDef) and item.name == fn.name and not item.decorator_list:
            candidates.append(replacement)
    if len(candidates) != 1:
        return ''
    (replacement,) = candidates
    lines = text.splitlines(keepends=True)
    after = [*lines[:fn.lineno - 1], indent(replacement, ' ' * fn.col_offset) + '\n', *lines[fn.end_lineno:]]
    ast.parse(''.join(after))
    return ''.join(unified_diff(lines, ''.join(after).splitlines(keepends=True), f'a/{location}', f'b/{location}'))


class LocalizedSympyEnvironment:
    """Pinned algebra repairs. The host alone sees tests and scoring labels."""

    def __init__(self, services):
        self.locations = {task_id: (location, owner, method, image)
                          for task_id, location, owner, method, image in TASKS.values()}
        self.tasks = {task.task_id: (task, bench) for bench in services.native_benchmarks
                      if bench.name == 'swe_bench' for tasks in (bench.train, bench.dev, bench.test) for task in tasks}
        self.task_environments = tuple(task.env for task, _ in self.tasks.values())

    def prepare(self, tasks):
        import subprocess
        import sys
        from flashrsi.integrations import _swe_grade
        # The official helper runs isolated (-I) and cannot see a PYTHONPATH-only install.
        checked = subprocess.run([sys.executable, '-I', '-c',
                                  "import httpx,runpy,sys; runpy.run_path(sys.argv[1])['check']()", _swe_grade.__file__],
                                 capture_output=True, timeout=20)
        if checked.returncode:
            raise ValueError('The isolated native SWE runner needs httpx and the pinned SWE-bench scorer')
        for task in tasks:
            if task.task_id not in self.locations:
                raise ValueError('Localized SWE profile requires a pinned SymPy algebra task')
            expected = self.locations[task.task_id][-1]
            actual = subprocess.check_output(['docker','image','inspect','--format','{{.Id}}',task.env],
                                             text=True,timeout=15).strip()
            if actual != expected:
                raise ValueError('Localized SymPy image changed')
        return {'tasks': [t.task_id for t in tasks], 'verifier_revision': verifier_revision(), 'model_calls': 0}

    async def run(self, agent, task):
        prepared, benchmark = self.tasks[task.task_id]
        if task != prepared:
            raise ValueError('Localized repair task changed')
        location, owner, method, expected = self.locations[task.task_id]
        image, base = await frozen_source(task, location, expected)
        fn = get_method(base, owner, method)
        context = '\n'.join(base.splitlines()[fn.lineno-1:fn.end_lineno])
        response = await agent.run(f'{task.question}\n\nRepair only {location}:{fn.name}. '
                                   f'Return one complete replacement method in a Python code block.\n{context}')
        if response.status != 'finished':
            raise RuntimeError('Native harness did not finish the localized SymPy task')
        patch = make_patch(base, location, fn, response.output)
        return await score_patch(agent, benchmark, task, response, patch, image, timeout=180)


SPEC = PluginSpec('swe-sympy-localized', 'environment', LocalizedSympyEnvironment,
                  dimensions=('T1',), stages=('S4',), requires=('frozen_task_assets', 'utility_oracle'),
                  scope='Native localized repair and SWE-bench verifier for pinned SymPy algebra tasks')
