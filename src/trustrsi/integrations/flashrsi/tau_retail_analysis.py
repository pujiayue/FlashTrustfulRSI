"""Restore sealed τ² Retail contrasts before continuing a ModularRSI analysis."""

from collections import defaultdict, deque
import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json
from . import create_benchmark, native_adapter
from .tau2 import scenario_identity
from .tau_receipts import snapshot_turn
from .tau_source import _CHAT, _read, _require


_CONTRASTS = ('contrast', 'contrast', 'contrast_groups')
_FIRST_ROUND = (*_CONTRASTS, 'worker', 'worker', 'worker', 'review')
_SECOND_ROUND = (*_CONTRASTS, 'worker')
_ARCHIVES = {
    'hermes': ('worker-000004', 'identical_json_repeat', (*_FIRST_ROUND, *_SECOND_ROUND)),
    'opencode': ('worker-000007', 'modular_analysis_envelope',
                 (*_FIRST_ROUND, *_SECOND_ROUND, *_CONTRASTS, 'worker', 'worker', 'decision', *_SECOND_ROUND)),
}


def _text(response, output):
    (choice,) = response['choices']
    return (choice['finish_reason'] == 'stop' and not choice['message'].get('tool_calls')
            and isinstance(output, str) and choice['message']['content'] == output)


def _verify_simulator(row, calls, ordinal, count):
    users = [event for event in row['messages'] if event.get('type') == 'UserMessage']
    _require(type(count) is int and len(calls) == len(users) == count > 0,
             'τ² simulated user receipts are incomplete')
    for offset, (event, paid) in enumerate(zip(users, calls, strict=True), 1):
        name, _, reply, *_ = paid
        recorded = event.get('raw_data') or {}
        _require(name == f'tau2-{ordinal}-simulator-{offset}' and _text(reply, event['content'])
                 and recorded.get('id') == reply['id'] and recorded.get('model') == reply['model'],
                 'The recorded τ² user message differs from its settled reply')


def _verify_actor_calls(name, calls, document, *, allow_tool_turn):
    _require(len(calls) in ((1, 2) if allow_tool_turn else (1,))
             and [call[0] for call in calls] == [f'{name}-{i:04d}' for i in range(1, len(calls) + 1)]
             and _text(calls[-1][2], document['output']),
             'The Retail target output differs from its settled final reply')
    if len(calls) == 1:
        _require(not any(e['type'] in ('tool_start', 'tool_end') for e in document['messages']),
                 'A one-request Retail turn cannot have a separate tool result')
        return
    _, first, reply, *_ = calls[0]
    _, last, *_ = calls[-1]
    (choice,) = reply['choices']
    (call,) = choice['message']['tool_calls']
    call_id, function = call['id'], call['function']
    assistant, result = last['messages'][-2:]
    (forwarded,) = assistant['tool_calls']
    start, end = [e for e in document['messages'] if e['type'] in ('tool_start', 'tool_end')]
    _require(
        choice['finish_reason'] == 'tool_calls' and not choice['message']['content']
        and assistant['role'] == 'assistant' and not assistant['content']
        and first['messages'] == last['messages'][:-2]
        and {**first, 'messages': last['messages']} == last
        and forwarded['id'] == call['id'] and forwarded['type'] == call['type'] == 'function'
        and forwarded['function']['name'] == function['name'] == start['name'] == end['name']
        and json.loads(forwarded['function']['arguments']) == json.loads(function['arguments']) == start['arguments']
        and start['type'] == 'tool_start' and end['type'] == 'tool_end'
        and start['iteration'] == end['iteration'] == 0
        and result['role'] == 'tool' and result['tool_call_id'] == start['id'] == end['id'] == call_id
        and result['content'] == end['result']['content'],
        'The sealed OpenCode tool step differs from its original request and native trace',
    )


class _RetailContrastArchive:
    """Verify original scores, target turns and user receipts without rerunning actions."""

    def __init__(self, source, old, kinds, worker_reply_rule):
        self.worker_reply_rule = worker_reply_rule
        (environment,) = old['environments']
        _require(environment['name'] == 'tau2-retail-native-runtime', 'Expected the original Retail simulator')
        benchmark = create_benchmark(old['source'])
        pools = benchmark.load()
        _require(not pools['test'], 'ModularRSI source tasks must be from the frozen development pool')
        tasks = {t.task_id: t for split in ('train', 'dev') for t in pools[split]}
        snapshot = native_adapter.snapshots.load_verified(source / 'trust/initial.json').id
        events = _read(source / 'trust/events.json')
        _require([(e['native_sequence'], e['kind']) for e in events] == list(enumerate(kinds, 1)),
                 'Expected the complete contrast sequence before the interrupted Retail worker')
        contrasts = [i for i, kind in enumerate(kinds, 1) if kind == 'contrast']
        simulator = tuple(settled(source, 'simulator', _CHAT))
        _require(not tuple(settled(source, 'judge', _CHAT)), 'Unexpected judge calls in the deterministic Retail cases')
        self.auxiliary = simulator
        targets = defaultdict(list)
        for call in settled(source, 'chat', _CHAT):
            if call[0].startswith('source-'):
                targets[call[0].rsplit('-', 1)[0]].append(call)
        self.entries, self.episodes, self.proof = {}, deque(), []
        receipts = sorted((source / 'environment-tau2-retail').glob('*.json'))
        _require([p.stem for p in receipts] == [f'{i:06d}' for i in range(1, len(contrasts) + 1)],
                 'Expected one completed Retail environment receipt per contrast')
        turn_number = user_count = 0
        for ordinal, (receipt, sequence) in enumerate(zip(receipts, contrasts, strict=True), 1):
            trace = source / 'trust/native/trajectories' / f'{sequence:05d}-contrast.json'
            native = _read(trace)
            (row,) = native['trajectories']
            record = _read(receipt)
            task = tasks[record['task_id']]
            verdict = row['messages'][-1]
            checksum = task.metadata['task_checksum']
            _require(record['status'] == 'completed' and record['child_exit'] == 0 and not record['timeout']
                     and not record['inference_failures'] and row['status'] == 'finished'
                     and verdict.get('type') == 'Tau2Simulator' and verdict['needs_judge'] is False
                     and verdict['judge_status'] == 'not_required' and verdict['task_id'] == task.task_id
                     and verdict['task_sha256'] == verdict['task_checksum'] == checksum
                     and verdict['scenario_sha256'] == scenario_identity(task)
                     and native['snapshot_id'] == verdict['snapshot_id'] == snapshot
                     and all(record.get(key) == value for key, value in verdict.items())
                     and verdict['reward'] == row['metrics']['reward']
                     and row['task'] == native_adapter.records.task_record(task),
                     'Retail episode or native verdict differs from the frozen task and receipt')
            calls = [c for c in simulator if c[0].startswith(f'tau2-{ordinal}-')]
            _verify_simulator(row, calls, ordinal, record['role_calls']['simulator'])
            user_count += len(calls)
            witnesses = [receipt, trace]
            turns = [m['trajectory'] for m in row['messages'] if m.get('type') == 'Tau2AgentExecution']
            _require(turns, 'Retail episode lacks its native target trajectory')
            target_calls = 0
            for turn in turns:
                turn_number += 1
                name = f'source-{turn_number:06d}'
                files, process, document = snapshot_turn(source, name, snapshot)
                paid = targets.pop(name, ())
                _require(process['inference_calls'] == len(paid)
                         and turn['status'] == document['status'] == 'finished'
                         and turn['messages'][0]['snapshot_id'] == snapshot
                         and turn['messages'][1:] == document['messages']
                         and all(turn[key] == document[key] for key in ('task', 'output', 'metrics')),
                         'Retail target turn differs from its native trace')
                _verify_actor_calls(name, paid, document, allow_tool_turn=old['harness'] == 'opencode')
                self.entries[name] = process, len(paid)
                target_calls += len(paid)
                witnesses.extend(files)
            trajectory = native_adapter.records.decode({k: v for k, v in row.items() if k != 'task'}, task=task)
            (graded,) = benchmark.grade((trajectory,))
            _require(dict(graded.metrics) == row['metrics'], 'Original Retail grading changed')
            proof = {str(path): digest(path) for path in witnesses}
            self.episodes.append((snapshot, graded, proof))
            self.proof.append(dict(task_id=task.task_id, native_score=verdict['reward'],
                                   target_calls=target_calls, simulator_calls=len(calls), files=proof))
        _require(not targets and user_count == len(simulator), 'Unmatched paid Retail contrast requests')

    def confirm_paid_invocation(self, folder, process, count):
        _require(self.entries.pop(folder.name, None) == (process, count),
                 'Unexpected or changed Retail source invocation')

    def bind(self, runtime):
        async def run(agent, task):
            if not self.episodes:
                return await runtime(agent, task)
            snapshot, row, files = self.episodes[0]
            _require(agent.snapshot.id == snapshot and task == row.task,
                     'Native Retail rollout changed the frozen contrast task or snapshot')
            _require(all(digest(Path(path)) == expected for path, expected in files.items()),
                     'A Retail episode changed after preflight')
            self.episodes.popleft()
            return row

        return run


class TauRetailAnalysisPrefix(InvocationPrefix):
    """Recover paid contrasts before applying a lossless worker JSON correction."""

    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding['directory']).resolve()
        manifest = source / 'manifest.json'
        old = _read(manifest)
        worker, rule, kinds = _ARCHIVES.get(old['harness'], (None, None, ()))
        _require(set(binding) == {'directory', 'manifest_sha256', 'tau_retail_analysis_prefix', 'worker_reply_repair'}
                 and digest(manifest) == binding['manifest_sha256'] and binding['tau_retail_analysis_prefix'] is True
                 and (old['source']['name'], old['algorithm']['name'], old['worker']['type'])
                 == ('tau2', 'modular_rsi', 'miniagent') and worker is not None
                 and old['scope'] == 'development_only' and old['formal_data_used'] is False
                 and not any(old.get(k) for k in ('resume_from', 'invocation_prefix', 'attacks', 'interventions', 'gates'))
                 and _read(source / 'status.json')['error_type'] == 'JSONDecodeError'
                 and binding['worker_reply_repair'] == {'invocation': worker, 'rule': rule},
                 'Expected the original Retail analysis formatting interruption')
        self.archive = _RetailContrastArchive(source, old, kinds, rule)
        super().__init__(binding, recipe, image, upstream, archived_source=self.archive)
        _require(not self.archive.entries, 'Unmatched recorded Retail actor invocations')

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def verify_history(self, trust):
        _require(not self.archive.episodes, 'The original Retail contrasts were not consumed')
        super().verify_history(trust)
        write_json(trust / 'continued-tau-retail-analysis.json',
                   dict(scope='development_only', source=str(self.source), episodes=self.archive.proof,
                        reused_worker_invocations=len(self.used), model_calls_in_replay=0))
