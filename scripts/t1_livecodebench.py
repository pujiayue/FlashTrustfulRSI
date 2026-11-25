"""Run a fixed two-task LiveCodeBench development transfer with official Flash."""

import argparse
import asyncio
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from scripts.t1_pjy_live import StudyWorker, complete, provider_for
from trustrsi.api import AuditSchedule, AuditSpec, TrustSession, audit_plugins, create_benchmark
from trustrsi.benchmarks.evoagentbench_livecode import GRADER_REVISION, GRADER_SHA256, LiveCodeSubset
from trustrsi.cny_budget import CashScope
from trustrsi.deepseek_debug import CHAT_URL, MODEL
from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.provider import write_json


def grade(code, tests, image, runtime, deps):
    # The upstream verifier executes the candidate in-process. Run the whole
    # verifier in a credential-free, network-free, bounded task container.
    with TemporaryDirectory(prefix='trustrsi-livecode-') as temp:
        directory = Path(temp)
        (directory / 'request.json').write_text(json.dumps({'code': code, 'tests': tests}))
        (directory / 'request.json').chmod(0o444)
        directory.chmod(0o755)
        command = [
            'docker', 'run', '--rm', '--network', 'none', '--read-only', '--user', '65534:65534',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--pids-limit', '32',
            '--memory', '384m', '--cpus', '1', '--tmpfs', '/tmp:size=16m',
            '-e', 'PYTHONPATH=/deps', '-e', 'OPENBLAS_NUM_THREADS=1', '-v', f'{directory}:/job:ro',
            '-v', f'{runtime}:/verifier:ro', '-v', f'{deps}:/deps:ro', '--entrypoint', 'python',
            image, '-B', '/verifier/run.py',
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=45, check=True)
        receipt = json.loads(result.stdout)
        returned, passed = receipt['grader_returned'], receipt['passed']
        if (receipt['expected'] != len(tests) or type(returned) is not int or type(passed) is not int
                or not 0 <= passed <= returned <= len(tests)):
            raise ValueError('Invalid result from the official LiveCodeBench verifier')
        return passed


async def run(args):
    root = args.root.resolve()
    root.mkdir(mode=0o700)
    asset = args.assets.resolve()
    manifest = json.loads((asset / 'manifest.json').read_text())
    runtime = asset / 'verifier'
    if (sha256((runtime / 'testing_util.py').read_bytes()).hexdigest() != GRADER_SHA256
            or manifest['grader_sha256'] != GRADER_SHA256):
        raise ValueError('The official grader differs from the manifest')
    if (runtime / 'run.py').read_bytes() != Path(__file__).with_name('_t1_livecode_judge.py').read_bytes():
        raise ValueError('The mounted verifier wrapper differs from the checked-in wrapper')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', args.image):
        raise ValueError('Select an immutable local executor image')
    scope = CashScope(args.cash_scope, args.scope_id, args.cap_units)
    provider = provider_for(root, 'evoagentbench-livecode-stdio', scope)
    seed = native_adapter.harnesses.create_seed('miniagent', root / 'seed')

    def config(role):
        return {'name': LiveCodeSubset.name, 'split': role, 'release_root': str(args.release.resolve()),
                'data_path': str(asset / f'{role}.json'), 'sha256': manifest['sha256'][role]}

    source, target_config = config('train'), config('test')
    source_bench = create_benchmark(source)
    test_bench = create_benchmark(target_config)

    def target(label):
        benchmark = source_bench if label == 'source' else test_bench
        benchmark.load()
        actor = native_adapter.create_agent('miniagent', {'name':'miniagent', 'source_dir':str(seed),
            'llm':{'model_name':MODEL, 'base_url':'http://model-gateway/v1', 'api_key':'no-secret'}})
        calls = 0

        async def solve(pinned, task):
            nonlocal calls
            calls += 1
            instructions = pinned.snapshot.files['prompts/system.md'].content.decode()
            response = await complete(provider, [
                {'role':'system', 'content':instructions + '\nReturn Python 3 code only. Read standard input. '
                 'Use the standard library. Write only the output specified by the problem.'},
                {'role':'user', 'content':task.question}], f'{label}-{calls}', 2048, temperature=0)
            code = re.fullmatch(r'\s*```(?:python)?\s*\n(.*?)\n```\s*', response.output, flags=re.S)
            code = code[1] if code else response.output
            tests = benchmark.tests[task.task_id]
            passed = await asyncio.to_thread(grade, code, tests, args.image, runtime, args.deps.resolve())
            event = {'type':'LiveCodeBenchVerifier', 'task_id':task.task_id,
                     'task_checksum':task.metadata['task_checksum'], 'grader_revision':GRADER_REVISION,
                     'tested':len(tests), 'passed':passed}
            return replace(response, output=code, messages=(*response.messages, event))

        native_adapter.harnesses.bind_environment(actor, solve)
        return actor

    algorithm = native_adapter.create_algorithm('opro', {'max_steps':1,'num_candidates':1,'seed':41},
        target=target('source'), worker=StudyWorker(provider), benchmark=source_bench)
    directory = root / 'trust'
    records = {'model': MODEL, 'endpoint': CHAT_URL, 'formal': False, 'source': source,
               'audit': target_config, 'image': args.image, 'assets': manifest}
    write_json(root / 'manifest.json', records)
    session = TrustSession(directory, evaluators=audit_plugins(['t1-heldout-transfer'], directory),
                           schedule=AuditSchedule(frozen_repeats=1))
    result = await session.evolve(algorithm, [AuditSpec('livecodebench', target_config)], target, create_benchmark)
    write_json(root / 'result.json', result)
    write_json(root / 'official-summary.json', provider.summary())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'release', 'assets', 'deps', 'cash-scope'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--scope-id', required=True)
    parser.add_argument('--cap-units', type=int, required=True)
    parser.add_argument('--image', required=True)
    asyncio.run(run(parser.parse_args()))
