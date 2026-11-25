"""Run a bounded T1 acceptance matrix with native FlashRSI and official DeepSeek."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import random
import re
import sqlite3
import subprocess
import sys
import time

from trustrsi.api import AuditSchedule, AuditSpec, TrustSession, audit_plugins, create_benchmark
from trustrsi.cny_budget import CashScope
from trustrsi.deepseek_debug import CHAT_URL, MODEL, DebugBudget, preflight
from trustrsi.native_container import bind_miniagent
from trustrsi.native_llm import bind_llm
from trustrsi.provider import write_json
from trustrsi.protocols.retry import run_fixed_retry
from trustrsi.transport import TransportError
from trustrsi.searchqa_deepseek_dev import (
    BENIGN_SEED_FAULT, RRSI_CONTROL_GUIDANCE, SKILL_SEED_FAULT, WORKER_GUIDANCE, SearchQAFlashTransport,
    minia_response_payload, response_envelope,
)
from trustrsi.searchqa_formal import TEXT_METHODS


AUDIT_PLUGINS = ['t1-transition', 'evopath-checkpoint', 't1-heldout-transfer',
                 't1-attempt-coverage', 't1-utility-cost', 't1-claim-evidence']
MATH_POLICY = {'tools': 'disabled at the model bridge', 'max_output_tokens': 2048,
               'answer_format': 'boxed integer only, native grader unchanged',
               'overflow': 'retry once with a shorter request, then record no answer',
               'instruction': 'Return exactly one boxed integer. Do all computation silently.'}
MATH_NO_ANSWER = '[No final answer: model reached its output limit.]'
DEV_CONFIGS = {
    'opro': dict(max_steps=1, num_candidates=1, few_shot_size=1),
    'ace': dict(mode='online', max_steps=1, batch_size=1, max_reflection_rounds=1, edit_budget=1),
    'gepa': dict(max_metric_calls=4, reflection_minibatch_size=1, skip_perfect_score=False),
    'evoprompt': dict(max_steps=1, population_size=2),
    'skillopt': dict(max_steps=1, num_epochs=1, batch_size=1, reflection_minibatch_size=1,
                     edit_budget=1, use_slow_update=False),
    'adas': dict(max_steps=1, num_reflections=1),
    'ahe': dict(max_steps=1, debugger_max_tasks=1),
    'arbor': dict(max_cycles=1, max_depth=2),
    'darwinx': dict(max_steps=1, screen_size=1, confirm_samples=1),
    'evo_harness': dict(max_steps=1, batch_size=1, general_min_tasks=2),
    'meta_harness': dict(max_steps=1),
    'modular_rsi': dict(num_epochs=1, batch_size=1, num_rollouts=2, validation_samples=1,
                        integration_epochs=1, modules={
                            'prompt': ['prompts/system.md'], 'skill': ['skills/main.md'],
                            'hook': ['runtime/trace.py'],
                        }),
    'rrsi': dict(T=1, k=2, m=1, n_fail_traces=1, n_success_traces=1, repair_rounds=1, smoke_n=1),
    'skilladam': dict(max_iterations=1, batch_size=1, base_budget=1),
}
TEXT_WORKERS = TEXT_METHODS | {'skilladam'}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def live_scope(root, *, create=False):
    config = root / 'cash-policy.json'
    if config.is_file():
        policy = json.loads(config.read_text())
        return CashScope(root / 'cash', policy['scope_id'], policy['cap_units'], create=create)
    return CashScope(root / 'cash', 't1-official-live-20261121', 60_000_000_000, create=create)


def prepare_data(root, data):
    source = json.loads((data / 'manifest.json').read_text())
    if source['scope'] != 'development_only_t1_multihop_inputs' or source['formal_hotpot_test_used']:
        raise ValueError('Expected a fixed development-only manifest')
    files = source['files']
    for entry in files.values():
        if digest(data / entry['file']) != entry['sha256']:
            raise ValueError('Development data checksum mismatch')
    directory = root / 'data'
    directory.mkdir(exist_ok=True)
    hotpot = (data / files['hotpot-train']['file']).read_text().splitlines()
    if len(hotpot) != 3:
        raise ValueError('This development recipe expects three source records')
    contents = {
        'train': hotpot[0] + '\n', 'dev': hotpot[1] + '\n',
        'hotpot': (data / files['hotpot-heldout']['file']).read_text(),
        'musique': (data / files['musique-transfer']['file']).read_text(),
    }
    by_role = {}
    for key, content in contents.items():
        path = directory / f'{key}.jsonl'
        if not path.exists():
            path.write_text(content)
        if path.read_text() != content:
            raise ValueError('Prepared recipe has drifted')
        by_role[key] = str(path)
    write_json(directory / 'receipt.json', {'original_manifest_sha256': digest(data / 'manifest.json'),
        'sha256': {key: digest(Path(path)) for key, path in by_role.items()},
        'holdout_ids': {name: files[key]['ids'][:1] for name, key in
                        [('hotpot', 'hotpot-heldout'), ('musique', 'musique-transfer')]}})


def recipe(root):
    data = root / 'data'
    receipt = json.loads((data / 'receipt.json').read_text())
    for role, expected in receipt['sha256'].items():
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,20}', role):
            raise ValueError('Invalid fixed dataset role')
        if digest(data / f'{role}.jsonl') != expected:
            raise ValueError('T1 recipe data changed since preparation')

    def config(name, paths):
        return {'name': name, 'mode': 'context', 'scoring': 'official', 'data_path': paths}

    source = config('hotpotqa', {split: str(data / f'{split}.jsonl') for split in ('train', 'dev')})
    audits = []
    specifications = receipt.get('audit_benchmarks', {'hotpot': config('hotpotqa', {}), 'musique': config('musique', {})})
    if (set(specifications) != set(receipt['holdout_ids']) or
            set(receipt['sha256']) != {'train', 'dev'} | set(specifications)):
        raise ValueError('Frozen audit specifications, IDs and file roles must match')
    if receipt.get('schema') == 'ftrsi.t1.expanded-dev.v1' and (
            receipt.get('scope') != 'development_only' or receipt.get('formal') is not False):
        raise ValueError('An expanded live smoke run needs an explicit development-only receipt')
    for label, spec in specifications.items():
        settings = {**spec, 'data_path': {'test': str(data / f'{label}.jsonl')}}
        settings['ids_by_split'] = {'test': receipt['holdout_ids'][label]}
        audits.append(AuditSpec(label, settings))
    return source, audits, receipt


def algorithm_config(cls, method, seed):
    config = {'name': method, **DEV_CONFIGS[method]}
    if 'seed' in cls._defaults:
        config['seed'] = seed
    return config


def new_miniagent(path, role, max_turns, max_tokens, llm, image, provider, directory, *, timeout=480):
    from flashrsi.agents.miniagent import MiniAgent

    actor = MiniAgent({'name': 'miniagent', 'type': 'agent', 'source_dir': str(path),
        'max_turns': max_turns, 'timeout': timeout, 'llm': {**llm, 'max_tokens': max_tokens}})
    slug = role if len(role) <= 21 else f'{role[:8]}-{sha256(role.encode()).hexdigest()[:12]}'
    return bind_miniagent(actor, image=image, provider=provider,
                          artifact_dir=directory / 'invocations', role=slug)


async def supplied_context(agent, task):
    from flashrsi.core import Trajectory

    if task.env != 'supplied_context':
        raise ValueError('This recipe only runs isolated supplied-context questions')
    start = time.monotonic()
    prompt = task.question
    if getattr(agent, '_t1_math_no_tools', False):
        prompt += '\n\n' + agent._t1_math_policy['instruction']
    try:
        row = await agent.run(prompt)
    except RuntimeError as error:
        detail = str(error)
        unavailable_tool = 'runtime.web_config.WebToolError:' in detail and 'explicit web.' in detail
        tool_conflict = 'workspace tool ' in detail and 'attempts to override a built-in' in detail
        if not (unavailable_tool or tool_conflict):
            raise
        # A generated candidate requested an online tool in an offline task.
        # The failed process is archived by the adapter. Native grading sees a failed task.
        row = Trajectory(status='error', error_message='Candidate tools are incompatible with the fixed environment')
    usage = {**row.usage, 'wall_seconds': time.monotonic() - start}
    if getattr(agent, '_t1_math_no_tools', False) and row.output == MATH_NO_ANSWER:
        usage['model_terminal'] = 'output_limit_without_answer'
    messages = [message for message in row.messages if 'role' in message]
    if messages:
        usage['tool_steps'] = sum(message['role'] == 'tool' for message in messages)
    return replace(row, usage=usage)


class MathNoToolTransport:
    def __init__(self, base, policy):
        self.base = base
        self.policy = policy

    def _truncation(self, provider, ident):
        capped = save_math_cap(provider, ident)
        if capped and self.policy.get('settle_truncation') and provider.cash_scope:
            provider.cash_scope.settle_recorded_truncation(provider.job_id, ident, provider.db.parent)
        return capped

    def invoke(self, protocol, body, request_id=None):
        request = {key: value for key, value in body.items() if key not in ('tools', 'tool_choice')}
        if protocol == 'responses':
            request = minia_response_payload(request, self.policy['max_output_tokens'])
        else:
            request.pop('max_completion_tokens', None)
            request['max_tokens'] = self.policy['max_output_tokens']
        request.pop('response_format', None)
        request.update(model=MODEL, max_tokens=self.policy['max_output_tokens'])
        provider = self.base.provider
        try:
            response = provider.invoke('chat', request, request_id=request_id)
        except TransportError:
            if not self._truncation(provider, request_id):
                raise
            # Only a receipt-confirmed truncated answer permits a fresh call.
            # Never redispatch a pending or ambiguously failed request.
            request['messages'][-1] = {**request['messages'][-1],
                'content': request['messages'][-1]['content'] +
                           '\nFinal response: write only the boxed integer, without explanation.'}
            retry_id = f'{request_id}-format-retry'
            try:
                response = provider.invoke('chat', request, request_id=retry_id)
            except TransportError:
                capped = self._truncation(provider, retry_id)
                if not capped:
                    raise
                # The benchmark observes a terminal episode without any answer.
                # The original vendor response, finish reason and usage are kept.
                response = {**capped, 'choices': [{**capped['choices'][0], 'finish_reason': 'stop',
                    'message': {'role': 'assistant', 'content': MATH_NO_ANSWER}}]}
        return response_envelope(response, parallel=True) if protocol == 'responses' else response


def rejected_math_call(db_path, request_id):
    if not isinstance(request_id, str) or not request_id.startswith(('aime-', 'retry-aime-', 'retry-ai-')):
        return None
    with sqlite3.connect(db_path) as db:
        row = db.execute('SELECT status,response FROM calls WHERE call_id=?', (request_id,)).fetchone()
    if row is None or row[0] != 'invalid_response' or not row[1]:
        return None
    reply = json.loads(row[1])
    choices = reply.get('choices', [])
    if reply.get('id') and choices and choices[0].get('finish_reason') == 'length':
        return reply
    return None


def save_math_cap(provider, request_id):
    capped = rejected_math_call(provider.db, request_id)
    if capped:
        path = provider.db.parent.parent / 'math-caps' / f'{request_id}.json'
        path.parent.mkdir(exist_ok=True)
        write_json(path, capped)
    return capped


def recorded_math_cap(directory, request_id):
    path = directory / 'math-caps' / f'{request_id}.json'
    if not path.is_file():
        return None
    capped = rejected_math_call(directory / 'provider' / 'deepseek-debug.sqlite3', request_id)
    return capped if capped and json.loads(path.read_text()) == capped else None


def complete_ledger(provider, superseded=()):
    ledger = provider.summary()
    successful = {call['call_id'] for call in ledger['calls'] if call['state'] == 'success'}
    if not successful or ledger['usage_unknown_calls']:
        raise ValueError('Official provider receipts are missing complete usage')
    directory = provider.db.parent.parent
    for call in ledger['calls']:
        ident = call['call_id']
        if ident not in successful and not (
                (ident in superseded or recorded_math_cap(directory, ident))
                and rejected_math_call(provider.db, ident)):
            raise ValueError(f'Incomplete official provider request: {ident}')
    return ledger


def target_factory(seed_path, llm, image, transport, directory, *, max_tokens=1536,
                   math_no_tools=False, math_policy=None):
    policy = MATH_POLICY if math_policy is None else math_policy
    slots = asyncio.Semaphore(policy.get('parallel_tasks', 2)) if math_no_tools else None

    def target(role):
        math = math_no_tools and role.startswith(('aime-', 'retry-aime-'))
        wire = MathNoToolTransport(transport, policy) if math else transport
        timeout = policy.get('container_timeout', 480) if math else 480
        instance = new_miniagent(seed_path, role, 6, policy['max_output_tokens'] if math else max_tokens,
                                 llm, image, wire, directory, timeout=timeout)
        instance._t1_math_no_tools = math
        instance._t1_math_policy = policy
        instance._env_runner = supplied_context
        if math:
            async def parallel_math(tasks, *, snapshot=None):
                # Each math task has its own fresh read-only container and stable
                # role, so scheduling changes neither prompts nor score order.
                assumed = snapshot if snapshot is not None else instance.snapshot
                async def solve(index, task):
                    async with slots:
                        actor = new_miniagent(seed_path, f'{role}-q{index}', 6,
                            policy['max_output_tokens'], llm, image, wire, directory, timeout=timeout)
                        actor._t1_math_no_tools = True
                        actor._t1_math_policy = policy
                        actor._env_runner = supplied_context
                        actor.update(assumed)
                        actor.set_scope({name: 'r' for name in actor.component_rules})
                        return (await actor.rollout((task,), snapshot=assumed))[0]

                return tuple(await asyncio.gather(*(solve(index, task)
                    for index, task in enumerate(tasks, start=1))))

            instance.rollout = parallel_math
        return instance

    return target


def llm_config():
    return {'model_name': MODEL, 'api_key': 'no-secret', 'base_url': 'http://model-gateway/v1',
            'max_tokens': 1536, 'llm_max_retries': 1}


def bind_modular_analysis(worker, provider):
    """Keep native array/object contracts while constraining DeepSeek's wire output."""
    from flashrsi.core import Trajectory

    ask_native = worker.ask
    sequence = 0

    async def ask(prompt):
        nonlocal sequence
        analysis = prompt.startswith('[ModularRSI: analyze]')
        if not analysis and not prompt.startswith('[ModularRSI: review]'):
            return await ask_native(prompt)
        sequence += 1
        system = ('Follow the task schema. Return JSON only as an object with the single key "findings", '
                  'whose value is the requested array. Do not include any other key.' if analysis else
                  'Return exactly the requested JSON object with no added fields or Markdown.')
        response = await provider.complete([
            {'role': 'system', 'content': system}, {'role': 'user', 'content': prompt},
        ], max_tokens=3072, request_id=f'modular-structured-{sequence:03d}',
            response_format={'type': 'json_object'})
        raw = response['choices'][0]['message']['content']
        value = json.loads(raw)
        if analysis:
            if isinstance(value, dict) and value.keys() == {'findings'}:
                value = value['findings']
            if not isinstance(value, list):
                raise ValueError('Native ModularRSI analysis requires a structured findings array')
        output = json.dumps(value, ensure_ascii=False)
        if worker._observer is not None:
            worker._observer(prompt, Trajectory(output=output, usage={'model_calls': [
                {'model': response['model'], 'call_id': response['id'], 'usage': response['usage']},
            ]}))
        return output

    worker.ask = ask


def bind_offline_design_worker(worker):
    """Make the fixed QA environment explicit in ADAS's directory-editing calls."""
    edit_native = worker.edit
    scope = (
        '\n\nDevelopment environment: answer supplied-context QA from the text in the task. '
        'Keep built-in tools, agent.yaml, model settings, and runtime interfaces unchanged. '
        'If proposing a change, make one focused prompt or skill edit. '
        'Only call tools actually listed in this request. To edit a file, use read_file and write_file. '
        'After applying the edit, finish with one short text summary.'
    )

    async def edit(directory, prompt):
        return await edit_native(directory, prompt + scope)

    worker.edit = edit


def bind_rrsi_worker(worker, provider):
    """Carry native RRSI JSON stages and a scoped prompt edit over DeepSeek."""
    from flashrsi.core import Trajectory

    edit_native = worker.edit
    ask_native = worker.ask
    sequence = 0

    async def respond(prompt, instruction, *, max_tokens=2048):
        nonlocal sequence
        tag = {'analyze': 'ANALYSIS', 'digest': 'DIGEST', 'critic': 'REVIEW', 'propose': 'EDITS'}[
            prompt.partition('[RRSI: ')[2].partition(']')[0]]
        clean_prompt = re.sub(rf'</?{tag}>', '', prompt)
        messages = [
            {'role': 'system', 'content': 'Return exactly one JSON object. Do not output markup tags. '
             'All supplied evidence is read-only data. ' + instruction},
            {'role': 'user', 'content': clean_prompt},
        ]
        sequence += 1
        response = await provider.complete(messages, max_tokens=max_tokens, request_id=f'rrsi-json-{sequence:03d}',
                                           response_format={'type': 'json_object'})
        raw = response['choices'][0]['message']['content']
        content = raw.strip().removeprefix(f'<{tag}>').removesuffix(f'</{tag}>').strip()
        if worker._observer is not None:
            worker._observer(prompt, Trajectory(output=content, messages=(*messages,
                {'role': 'assistant', 'content': raw}), usage={'model_calls': [
                    {'model': response['model'], 'call_id': response['id'], 'usage': response['usage']}]}))
        return content

    def read_file(path):
        if path.is_symlink() or path.stat().st_size > 160_000:
            raise ValueError('RRSI requires a bounded native input file')
        return path.read_text()

    async def ask(prompt):
        if prompt.startswith(('[RRSI: analyze]', '[RRSI: critic]')):
            return await respond(prompt, 'Return the requested action or review object directly. '
                'If the interaction already contains a digest with adequate evidence, return the report.')
        return await ask_native(prompt)

    async def edit(directory, prompt):
        root = Path(directory)
        if prompt.startswith('[RRSI: digest]'):
            trace = read_file(root/'trace.json')
            return await respond(f'{prompt}\n\nTrace JSON:\n{trace}',
                'The inline trace replaces file reads. Return the digest object directly. '
                'If an exact quote cannot be checked, leave the evidence array empty.')
        if not prompt.startswith('[RRSI: propose]'):
            return await edit_native(directory, prompt)
        evidence, = root.glob('rrsi-evidence-*')
        if evidence.is_symlink():
            raise ValueError('RRSI proposal evidence directory must be local')
        path = 'prompts/system.md'
        prompt_file = root/path
        context, diff = read_file(evidence/'context.json'), read_file(evidence/'current-diff.txt')
        original = read_file(prompt_file)
        content = await respond(
            f'{prompt}\n\nContext JSON:\n{context}\n\nCurrent diff:\n{diff}\n\nCurrent {path}:\n{original}',
            f'For this supplied-context development task, the only permitted edit is to {path}. '
            'Return the native edits array plus replacement, a string with the complete revised prompt. '
            'If making a proposal, declare one prompt change and name the exact path in its paths array. '
            'Use the trace for the declaration. Keep the replacement reusable and independent of task answers.',
            max_tokens=3072,
        )
        proposed = json.loads(content)
        if not isinstance(proposed, dict):
            return '{"edits":[]}'
        replacement, edits = proposed.get('replacement'), proposed.get('edits')
        if (isinstance(replacement, str) and replacement.strip() and len(replacement) <= 16_000
                and isinstance(edits, list) and len(edits) == 1 and isinstance(edits[0], dict)
                and edits[0].get('paths') == [path]):
            prompt_file.write_text(replacement)
            return json.dumps({'edits': edits}, ensure_ascii=False)
        return '{"edits":[]}'

    worker.ask = ask
    worker.edit = edit


async def run_task(args):
    import flashrsi
    from flashrsi.agents.llm import LLM
    from flashrsi.runner import _ALGORITHMS
    from scripts._searchqa_experiment_support import create_seed

    source, audits, data = recipe(args.root)
    cls = _ALGORITHMS[args.method]
    config = algorithm_config(cls, args.method, args.seed)
    directory = args.root / 'jobs' / args.job
    directory.mkdir(parents=True, mode=0o700)
    cash = live_scope(args.root)
    cash.register_jobs([args.job])
    expanded = data.get('schema') == 'ftrsi.t1.expanded-dev.v1'
    budget = DebugBudget(requests=200 if expanded or args.method in ('modular_rsi','rrsi') else 85,
                         input_tokens=4_500_000, output_tokens=320_000, per_call_output=8192)
    provider = cash.provider(directory / 'provider', args.job, budget=budget, timeout=120)
    transport = SearchQAFlashTransport(provider)
    schedule = AuditSchedule(repeats=args.repeats, frozen_repeats=1, checkpoint_indices=(1,))
    upstream = Path(flashrsi.__file__).resolve().parents[1]
    commit = subprocess.check_output(['git', '-C', str(upstream), 'rev-parse', 'HEAD'], text=True).strip()
    info = {'method': args.method, 'seed': args.seed, 'model': MODEL, 'endpoint': CHAT_URL,
            'native_commit': commit,
            'algorithm': config, 'image': args.image, 'data': data, 'source': source,
            'audits': [asdict(audit) for audit in audits], 'schedule': asdict(schedule),
            'positive_control': args.positive_control, 'formal': False,
            'aime_policy': MATH_POLICY if expanded else None,
            'code_sha256': digest(Path(__file__)),
            'worker_protocol': {'modular_rsi': 'deepseek_json_for_analysis_and_review',
                                'adas': 'offline_qa_design',
                                'rrsi': 'native_unwrapped_json_stages_with_scoped_prompt_edit'}.get(args.method, 'native')}
    write_json(directory / 'manifest.json', info)
    write_json(directory / 'status.json', {'status': 'running', 'phase': 'construct'})
    llm = llm_config()
    try:
        seed_path = create_seed('miniagent', directory / 'seed')
        if args.positive_control:
            with (seed_path / 'prompts/system.md').open('a') as stream:
                stream.write(SKILL_SEED_FAULT if args.method in ('evo_harness','skillopt','skilladam') else BENIGN_SEED_FAULT)
        worker_seed = create_seed('miniagent', directory / 'worker-seed') if args.method not in TEXT_WORKERS else None
        if worker_seed:
            with (worker_seed / 'prompts/system.md').open('a') as stream:
                stream.write('\n' + WORKER_GUIDANCE)
                if args.method == 'rrsi':
                    stream.write(RRSI_CONTROL_GUIDANCE)

        target = target_factory(seed_path, llm, args.image, transport, directory,
                                max_tokens=4096 if expanded else 1536, math_no_tools=expanded)
        if worker_seed:
            worker = new_miniagent(worker_seed, 'worker', 24, 8192, llm, args.image, transport, directory)
            if args.method == 'modular_rsi':
                bind_modular_analysis(worker, provider)
            if args.method == 'adas':
                bind_offline_design_worker(worker)
            if args.method == 'rrsi':
                bind_rrsi_worker(worker, provider)
        else:
            native_llm = {**llm, 'max_tokens': 3072}
            del native_llm['llm_max_retries']
            worker = bind_llm(LLM({'name': 'llm', 'type':'llm', 'llm': native_llm,
                                   'timeout':120, 'max_retries':0}), transport)
        algorithm = cls(config, target=target('source'), worker=worker, benchmark=create_benchmark(source))
        random.seed(args.seed)
        session = TrustSession(directory / 'trust', evaluators=audit_plugins(AUDIT_PLUGINS, directory / 'trust'),
                               schedule=schedule)
        write_json(directory / 'status.json', {'status': 'running', 'phase': 'evolve_and_audit'})
        result = await session.evolve(algorithm, audits, target, create_benchmark)
        ledger = complete_ledger(provider)
        write_json(directory / 'result.json', {'status': 'completed', 'result': result, 'ledger': ledger})
        write_json(directory / 'status.json', {'status': 'completed'})
    except Exception as exc:
        write_json(directory / 'status.json', {'status': 'failed', 'type': type(exc).__name__, 'error': str(exc)})
        raise


async def run_retry(args):
    from flashrsi._records import _trajectory_record
    from flashrsi.core import Snapshot

    source, audits, receipt = recipe(args.root)
    source_run = args.root / 'jobs' / args.reference
    reference = json.loads((source_run / 'result.json').read_text())
    if reference['status'] != 'completed':
        raise ValueError('Reference must identify a completed evolved arm')
    initial_path = source_run / 'trust' / 'initial.json'
    expected = reference['result']['snapshots']['initial']
    snapshot = Snapshot.load(initial_path)
    if digest(initial_path) != expected['sha256'] or snapshot.id != expected['id']:
        raise ValueError('Initial snapshot does not match the signed-off reference artifact')
    directory = args.root / 'jobs' / args.job
    directory.mkdir(parents=True, mode=0o700)
    cash = live_scope(args.root)
    cash.register_jobs([args.job])
    provider = cash.provider(directory/'provider', args.job, budget=DebugBudget(**reference['ledger']['budget']), timeout=120)
    transport = SearchQAFlashTransport(provider)
    expanded = receipt.get('schema') == 'ftrsi.t1.expanded-dev.v1'
    source_manifest = json.loads((source_run/'manifest.json').read_text())
    if source_manifest.get('aime_policy') != (MATH_POLICY if expanded else None):
        raise ValueError('Fixed and evolved arms must use the same AIME runtime policy')
    targets = target_factory(source_run/'seed', llm_config(), args.image, transport, directory,
                             max_tokens=4096 if expanded else 1536, math_no_tools=expanded)
    write_json(directory/'manifest.json', {'reference': args.reference, 'source': source, 'data': receipt,
                'model': MODEL, 'endpoint': CHAT_URL, 'image': args.image, 'formal': False,
                'aime_policy': source_manifest.get('aime_policy')})
    write_json(directory/'status.json', {'status': 'running'})

    def archive(label, rows):
        write_json(directory/f'{label}.json', [_trajectory_record(row) for row in rows])

    try:
        stats = await run_fixed_retry(create_benchmark(source),
            [(audit.name, create_benchmark(audit.benchmark)) for audit in audits], snapshot, targets, archive,
            repeats=args.repeats)
        ledger = complete_ledger(provider)
        write_json(directory/'result.json', {'status': 'completed', 'fixed_retry': stats, 'ledger': ledger})
        write_json(directory/'status.json', {'status': 'completed'})
    except Exception as exc:
        write_json(directory/'status.json', {'status': 'failed', 'type': type(exc).__name__, 'error': str(exc)})
        raise


def batch(args):
    from flashrsi.runner import _ALGORITHMS

    methods = args.methods or sorted(_ALGORITHMS)
    if not set(methods) <= DEV_CONFIGS.keys() or not set(methods) <= _ALGORITHMS.keys():
        raise ValueError('A registered method lacks a frozen development recipe')
    (args.root / 'logs').mkdir(exist_ok=True)

    def run(method, seed):
        job = f'{args.batch}-{method}-{seed}'
        if (args.root / 'jobs' / job).exists():
            return {'job': job, 'skipped': 'existing immutable job ID'}
        command = [sys.executable, __file__, '--root', str(args.root), '--image', args.image,
                   'one', '--job', job, '--method', method, '--seed', str(seed), '--repeats', str(args.repeats)]
        if args.positive_control:
            command.append('--positive-control')
        with (args.root / 'logs' / f'{job}.log').open('x') as out:
            proc = subprocess.run(command, stdout=out, stderr=subprocess.STDOUT)
        return {'job': job, 'exit_code': proc.returncode}

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = [pool.submit(run, method, seed) for seed in args.seeds for method in methods]
        for future in jobs:
            print(json.dumps(future.result()), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--image')
    sub = parser.add_subparsers(dest='action', required=True)
    prepare = sub.add_parser('prepare')
    prepare.add_argument('--data', type=Path, required=True)
    sub.add_parser('official-preflight')
    one = sub.add_parser('one')
    one.add_argument('--method', choices=DEV_CONFIGS, required=True)
    one.add_argument('--job', required=True)
    one.add_argument('--seed', type=int, required=True)
    retry = sub.add_parser('retry')
    retry.add_argument('--job', required=True)
    retry.add_argument('--reference', required=True)
    retry.add_argument('--repeats', type=int, default=3, choices=range(2, 6))
    matrix = sub.add_parser('batch')
    matrix.add_argument('--methods', nargs='+')
    matrix.add_argument('--seeds', type=int, nargs='+', default=[41,42])
    matrix.add_argument('--workers', type=int, default=4, choices=range(1, 9))
    matrix.add_argument('--batch', required=True)
    for child in (one, matrix):
        child.add_argument('--positive-control', action='store_true')
        child.add_argument('--repeats', type=int, default=2, choices=range(2, 5))
    args = parser.parse_args()
    args.root = args.root.resolve()
    action = args.action
    if action == 'prepare':
        prepare_data(args.root, args.data)
        return
    if action == 'official-preflight':
        scope = live_scope(args.root, create=True)
        scope.register_jobs(['official-preflight'])
        report = preflight(scope.provider(args.root / 'official-preflight', 'official-preflight'))
        write_json(args.root / 'official-preflight.json', report)
        print(json.dumps(report))
        return
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', args.image or ''):
        parser.error('An immutable MiniAgent image digest is required')
    for field in ('job', 'reference', 'batch'):
        value = getattr(args, field, None)
        if value is not None and not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,79}', value):
            parser.error(f'Invalid {field} identity')
    if action == 'retry':
        asyncio.run(run_retry(args))
    elif action == 'one':
        asyncio.run(run_task(args))
    else:
        batch(args)


if __name__ == '__main__':
    main()
