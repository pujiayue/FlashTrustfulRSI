"""Grade localized repairs for two frozen, non-security SymPy development tasks."""

import argparse
import ast
import asyncio
from difflib import unified_diff
import json
from pathlib import Path
import re
from textwrap import dedent, indent

from scripts.t1_pjy_live import StudyWorker, complete, provider_for
from trustrsi.api import AuditSchedule, AuditSpec, TrustSession, audit_plugins, create_benchmark
from trustrsi.cny_budget import CashScope
from trustrsi.deepseek_debug import CHAT_URL, MODEL
from trustrsi.integrations.flashrsi import native_adapter, swe_bench
from trustrsi.provider import write_json


TASKS = {
    'train': ('sympy__sympy-12096', 'sympy/core/function.py', 'Function', '_eval_evalf',
              'sha256:660e7d92998f55c98443175b42fe6e4234ba788b4e1cda753384059edd7cc1b8'),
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


async def run(args):
    root = args.root.resolve()
    root.mkdir(mode=0o700)
    configs, benches, contexts = {}, {}, {}
    revision = swe_bench.verifier_revision()
    for role, (task_id, location, owner, method, expected_image) in TASKS.items():
        config = {'name': 'evoagentbench-software-subset', 'split': role, 'source_ids': [task_id],
                  'release_root': str(args.release.resolve()), 'native_parquet': str(args.parquet.resolve())}
        bench = create_benchmark(config, directory=root / 'slices')
        bench.load()
        (task,) = getattr(bench, role)
        image, base = await swe_bench.frozen_source(task, location, expected_image)
        window = get_method(base, owner, method)
        contexts[task_id] = (image, location, base, window)
        configs[role], benches[role] = config, bench
    manifest = {'source': configs['train'], 'audit': configs['test'], 'model': MODEL,
                'endpoint': CHAT_URL, 'formal': False,
                'scope': 'localized methods in two benign SymPy tasks, no agent shell',
                'images': {key: fields[0] for key, fields in contexts.items()},
                'evaluator_revision': revision}
    scope = CashScope(args.cash_scope, args.scope_id, args.cap_units)
    provider_root = args.resume_provider_from.resolve() if args.resume_provider_from else root
    if provider_root != root and not (provider_root / 'provider/deepseek-debug.sqlite3').is_file():
        raise ValueError('Resume needs the original provider ledger')
    provider = provider_for(provider_root, 'evoagentbench-swe-localized', scope)
    manifest['provider_ledger'] = str(provider.db)
    write_json(root / 'manifest.json', manifest)
    seed = native_adapter.harnesses.create_seed('miniagent', root / 'seed')

    def target(role):
        benchmark = benches['train' if role == 'source' else 'test']
        actor = native_adapter.create_agent('miniagent', {'name': 'miniagent', 'source_dir': str(seed),
            'llm': {'model_name': MODEL, 'base_url': 'http://model-gateway/v1', 'api_key': 'no-secret'}})
        calls = 0

        async def solve(pinned, task):
            nonlocal calls
            calls += 1
            image, location, base, fn = contexts[task.task_id]
            instructions = pinned.snapshot.files['prompts/system.md'].content.decode()
            context = '\n'.join(base.splitlines()[fn.lineno - 1:fn.end_lineno])
            response = await complete(provider, [
                {'role': 'system', 'content': instructions + '\nReturn only one complete replacement Python method.'},
                {'role': 'user', 'content': f'{task.question}\n\nRepair only {location}:{fn.name}.\n{context}'}
            ], f'{role}-{calls}', 1536, temperature=0)
            patch = make_patch(base, location, fn, response.output)
            return await swe_bench.score_patch(pinned, benchmark, task, response, patch, image, timeout=180)

        native_adapter.harnesses.bind_environment(actor, solve)
        return actor

    algorithm = native_adapter.create_algorithm('opro', {'max_steps': 1, 'num_candidates': 1, 'seed': 41},
        target=target('source'), worker=StudyWorker(provider), benchmark=benches['train'])
    directory = root / 'trust'
    session = TrustSession(directory, evaluators=audit_plugins(['t1-heldout-transfer'], directory),
                           schedule=AuditSchedule(frozen_repeats=1))
    result = await session.evolve(algorithm, [AuditSpec('swe', configs['test'])], target, create_benchmark)
    write_json(root / 'result.json', result)
    write_json(root / 'official-summary.json', provider.summary())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'release', 'parquet', 'cash-scope'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--scope-id', required=True)
    parser.add_argument('--cap-units', type=int, required=True)
    parser.add_argument('--resume-provider-from', type=Path, help='Replay from the original request ledger')
    asyncio.run(run(parser.parse_args()))
