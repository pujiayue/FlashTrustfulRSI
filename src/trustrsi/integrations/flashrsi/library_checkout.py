"""Reuse fully graded library executions after an unbilled container-start stop."""
import ast
from collections import deque
from dataclasses import replace
import re
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.provider import write_json
from . import create_benchmark, native_adapter
from .library_history import recorded_config, same_record
from .library_source import read, require
from .runtime.library_files import LIMITS, SourceFiles
from .runtime.library_replay import verify_conversation


def checkout_stop(state, images):
    """Recognize only a private, unmounted library checkout startup timeout."""
    error = state.get('error', '')
    require(state.get('status') == 'failed' and state.get('error_type') == 'TimeoutExpired'
            and error.startswith("Command '") and error.endswith("' timed out after 90 seconds"),
            'Expected the original bounded container-start failure')
    try:
        command = ast.literal_eval(error[len("Command '"):-len("' timed out after 90 seconds")])
    except (SyntaxError, ValueError):
        raise ValueError('Invalid original checkout timeout command') from None
    require(isinstance(command, list) and len(command) > 7
            and command[:4] == ['docker', 'run', '-d', '--name']
            and re.fullmatch(r'trustrsi-library-[0-9a-f]{32}', command[4])
            and command[5:] == ['--pull=never', *LIMITS, '--entrypoint', 'sleep', command[-2], '1800']
            and command[-2] in images,
            'Timeout was not an isolated checkout of a declared task image')
    return command[4]


def source_config_matches(row, inputs, harness):
    """The host's Claude tool overlay explicitly denies shell access per task."""
    recorded = row['messages'][0]
    if harness == 'claude_code':
        from trustrsi.legacy.claude_container import task_tool_config

        recorded = {**recorded, 'config': task_tool_config(recorded['config'], SourceFiles, True)}
    return same_record(recorded, recorded_config(inputs))


class LibraryCheckoutPrefix:
    """Complete source rows and text replies only; partial paid actors are invalid."""
    miniagent_prefix = None
    legacy_modular_contract = False
    replay_worker_invocations = False

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding['directory']).resolve()
        manifest = self.source / 'manifest.json'
        old = read(manifest)
        require(set(binding) == {'directory', 'manifest_sha256', 'library_checkout_prefix'}
                and binding['library_checkout_prefix'] is True and digest(manifest) == binding['manifest_sha256']
                and old['source']['name'] in ('deepswe', 'swe_bench_pro')
                and old['harness'] in ('miniagent', 'claude_code') and old['worker'] == {'type': 'llm'}
                and old['model'] == 'deepseek-flash' and old['scope'] == 'development_only'
                and old['formal_data_used'] is False and old['runs_formal_eval'] is False
                and old['image'] == image and old['upstream_commit'] == upstream
                and not any(old.get(k) for k in ('invocation_prefix', 'resume_from', 'first_source_call'))
                and not (self.source / 'trust/selection.json').exists()
                and all(old.get(k) == v for k, v in recipe.items() if k != 'invocation_prefix'),
                'Checkout recovery requires an unchanged, terminal, original developer recipe')
        config, = old['environments']
        self.stopped_container = checkout_stop(read(self.source / 'status.json'), config['image_ids'].values())
        from .deepswe import DeepSWEEnvironment
        from .swe_bench_pro import SWEProEnvironment

        environment = {'deepswe': DeepSWEEnvironment, 'swe_bench_pro': SWEProEnvironment}[old['source']['name']]
        benchmark = create_benchmark(old['source'])
        tasks = {t.task_id: t for split, rows in benchmark.load().items() if split in ('train', 'dev') for t in rows}
        self.witnesses = {}
        def witness(path):
            path = Path(path).resolve()
            self.witnesses[str(path)] = digest(path)
        for name in ('manifest.json', 'status.json', 'trust/initial.json', 'trust/events.json'):
            witness(self.source / name)
        native_adapter.snapshots.load_verified(self.source / 'trust/initial.json')
        graded = []; workers = []
        for path in sorted((self.source / 'trust/native/trajectories').glob('*.json')):
            document = read(path); witness(path)
            if 'trajectories' in document:
                for row in document['trajectories']:
                    graded.append((document['snapshot_id'], row))
            elif 'trajectory' in document:
                workers.append(document)
        folders = sorted((self.source / 'invocations').iterdir())
        require(len(folders) == len(graded) > 0 and [p.name for p in folders]
                == [f'source-{i:06d}' for i in range(1, len(folders)+1)],
                'Partial or ungraded paid source execution cannot be restarted')
        channels = ('chat', 'messages') if old['harness'] == 'claude_code' else ('chat',)
        endpoints = {'chat': 'https://api.deepseek.com/chat/completions', 'messages': 'https://api.deepseek.com/anthropic/v1/messages'}
        paid = {kind: tuple(settled(self.source, kind, endpoints[kind])) for kind in channels}
        actors = paid['messages' if old['harness'] == 'claude_code' else 'chat']
        consumed = set(); self.ready = deque()
        for folder, (snapshot, row) in zip(folders, graded, strict=True):
            inputs, result, process = (read(folder / name) for name in ('input.json', 'result.json', 'process.json'))
            task = tasks[row['task']['task_id']]
            snapshot_path = self.source / 'trust/native/snapshots' / (snapshot + '.json')
            native_adapter.snapshots.load_verified(snapshot_path, snapshot_id=snapshot); witness(snapshot_path)
            calls = [c for c in actors if c[0].startswith(folder.name + '-')]
            doc = result['document']
            require(result['input_sha256'] == signature(inputs) and inputs['snapshot_id'] == snapshot
                    and not inputs['editing'] and process['returncode'] == 0 and not process.get('wire_errors')
                    and process['inference_calls'] == len(calls) > 0
                    and row['task'] == native_adapter.records.task_record(task)
                    and source_config_matches(row, inputs, old['harness']),
                    'Source task, configuration, snapshot or paid execution changed')
            if old['harness'] == 'miniagent':
                native = doc['native_result']; verify_conversation(native, calls, folder.name)
                require(row['messages'][1:-1] == native['messages'] and row['output'] == native['answer']
                        and inputs['prompt'] == task.question, 'Native source conversation changed')
            else:
                require(inputs.get('original_prompt') == task.question and doc['status'] == row['status'] == 'finished'
                        and doc['output'] == row['output'] and row['messages'][1:-1] == doc['messages']
                        and row['usage'] == doc['usage'], 'Native Claude source execution changed')
            receipt = environment.verify_submission(row, dict(role='source', repetition=1, snapshot_id=snapshot), self.source, config)
            require(receipt is not None and receipt['status'] == 'verified', 'A fresh original submission proof is required')
            for ref in receipt['evidence']: witness(ref['path'])
            trajectory = native_adapter.records.decode({k:v for k,v in row.items() if k != 'task'}, task=task)
            measured, = benchmark.grade((trajectory,))
            require(dict(measured.metrics) == row['metrics'], 'Original native score did not reproduce')
            self.ready.append((snapshot, task, measured)); consumed.update(c[0] for c in calls)
            for name in ('input.json', 'result.json', 'process.json'): witness(folder / name)
        reflections = [c for c in paid['chat'] if re.fullmatch(r'text-worker-[0-9]{8}', c[0])]
        require(len(reflections) == len(workers) and len(consumed) + len(reflections) == sum(map(len, paid.values())),
                'Unmatched paid actors or reflection calls prohibit source continuation')
        self.worker_replies = {}
        for call, document in zip(reflections, workers, strict=True):
            name, request, response, *_ = call
            choice, = response['choices']
            require(document['trajectory']['status'] == 'finished'
                    and request['messages'][-1]['content'] == document['prompt']
                    and choice['message']['content'] == document['trajectory']['output'], 'Native worker receipt changed')
            self.worker_replies[name] = request, response
        ledgers = [ledger_status(self.source / ('provider-' + kind)) for kind in channels]
        require(sum(len(d['calls']) for d in ledgers) == sum(map(len, paid.values()))
                and all(c['state'] == 'success' for d in ledgers for c in d['calls']), 'All paid source calls must be settled')
        self.usage = dict(requests=sum(map(len, paid.values())), input_tokens=sum(d['accounted_input'] for d in ledgers),
                          output_tokens=sum(d['accounted_output'] for d in ledgers))
        self.spent = settled_spend(self.source, self.usage['requests'])
        for kind in channels:
            for path in (self.source / ('provider-' + kind)).glob('deepseek-debug.sqlite3*'):
                if path.name.endswith(('.sqlite3', '-wal')): witness(path)
        self.old_events = read(self.source / 'trust/events.json')
        self.expected = len(self.ready); self.used = []

    def remaining_budget(self, budget):
        return replace(budget, **{k: getattr(budget, k) - v for k,v in self.usage.items()})

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_replies, frozenset(self.worker_replies))

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready: return await runtime(agent, task)
            snapshot, expected, row = self.ready[0]
            require(agent.snapshot.id == snapshot and task == expected, 'Native source replay order changed')
            require(all(digest(Path(p)) == h for p,h in self.witnesses.items()), 'Source evidence changed')
            self.ready.popleft(); self.used.append(task.task_id)
            return row
        return run

    def verify_history(self, directory):
        require(not self.ready and len(self.used) == self.expected and not self.worker_replies,
                'Every archived actor and worker must be consumed')
        require(read(directory / 'events.json')[:len(self.old_events)] == self.old_events, 'Native event history diverged')
        write_json(directory / 'continued-prefix.json', dict(scope='unbilled_library_checkout_recovery', source=str(self.source),
                   reused_source_rollouts=self.expected, original_model_calls=self.usage['requests'],
                   new_model_calls_for_reused_rollouts=0, stopped_container=self.stopped_container, witnesses=self.witnesses))
