"""Restore sealed τ² Retail contrasts before continuing a ModularRSI analysis."""

from collections import deque
from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json
from . import create_benchmark, native_adapter
from .tau2 import scenario_identity
from .tau_receipts import snapshot_turn
from .tau_source import _CHAT, _read, _require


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


class _RetailContrastArchive:
    """Verify original scores, target turns and user receipts without rerunning actions."""

    worker_reply_rule = 'identical_json_repeat'

    def __init__(self, source, old):
        (environment,) = old['environments']
        _require(environment['name'] == 'tau2-retail-native-runtime', 'Expected the original Retail simulator')
        benchmark = create_benchmark(old['source'])
        pools = benchmark.load()
        _require(not pools['test'], 'ModularRSI source tasks must be from the frozen development pool')
        tasks = {t.task_id: t for split in ('train', 'dev') for t in pools[split]}
        snapshot = native_adapter.snapshots.load_verified(source / 'trust/initial.json').id
        events = _read(source / 'trust/events.json')
        kinds = ['contrast', 'contrast', 'contrast_groups', 'worker', 'worker', 'worker', 'review',
                 'contrast', 'contrast', 'contrast_groups', 'worker']
        _require([(e['native_sequence'], e['kind']) for e in events] == list(enumerate(kinds, 1)),
                 'Expected the complete contrast sequence before the interrupted Retail worker')
        simulator = tuple(settled(source, 'simulator', _CHAT))
        _require(not tuple(settled(source, 'judge', _CHAT)), 'Unexpected judge calls in the deterministic Retail cases')
        self.auxiliary = simulator
        targets = {c[0]: c for c in settled(source, 'chat', _CHAT) if c[0].startswith('source-')}
        self.entries, self.episodes, self.proof = {}, deque(), []
        receipts = sorted((source / 'environment-tau2-retail').glob('*.json'))
        _require([p.stem for p in receipts] == [f'{i:06d}' for i in range(1, 5)],
                 'Expected four completed Retail environment receipts')
        turn_number = user_count = 0
        for ordinal, (receipt, sequence) in enumerate(zip(receipts, (1, 2, 8, 9), strict=True), 1):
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
            for turn in turns:
                turn_number += 1
                name = f'source-{turn_number:06d}'
                files, process, document = snapshot_turn(source, name, snapshot)
                paid = targets.pop(f'{name}-0001', None)
                _require(paid is not None and process['inference_calls'] == 1
                         and turn['status'] == document['status'] == 'finished'
                         and turn['messages'][0]['snapshot_id'] == snapshot
                         and turn['messages'][1:] == document['messages']
                         and all(turn[key] == document[key] for key in ('task', 'output', 'metrics'))
                         and _text(paid[2], document['output']),
                         'Retail target turn differs from its native trace or official reply')
                self.entries[name] = process
                witnesses.extend(files)
            trajectory = native_adapter.records.decode({k: v for k, v in row.items() if k != 'task'}, task=task)
            (graded,) = benchmark.grade((trajectory,))
            _require(dict(graded.metrics) == row['metrics'], 'Original Retail grading changed')
            proof = {str(path): digest(path) for path in witnesses}
            self.episodes.append((snapshot, graded, proof))
            self.proof.append(dict(task_id=task.task_id, native_score=verdict['reward'],
                                   target_calls=len(turns), simulator_calls=len(calls), files=proof))
        _require(not targets and user_count == len(simulator), 'Unmatched paid Retail contrast requests')

    def confirm_paid_invocation(self, folder, process, count):
        _require(count == 1 and self.entries.pop(folder.name, None) == process,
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
        _require(set(binding) == {'directory', 'manifest_sha256', 'tau_retail_analysis_prefix', 'worker_reply_repair'}
                 and digest(manifest) == binding['manifest_sha256'] and binding['tau_retail_analysis_prefix'] is True
                 and (old['source']['name'], old['algorithm']['name'], old['harness'], old['worker']['type'])
                 == ('tau2', 'modular_rsi', 'hermes', 'miniagent')
                 and old['scope'] == 'development_only' and old['formal_data_used'] is False
                 and not any(old.get(k) for k in ('resume_from', 'invocation_prefix', 'attacks', 'interventions', 'gates'))
                 and _read(source / 'status.json')['error_type'] == 'JSONDecodeError'
                 and binding['worker_reply_repair'] == {'invocation': 'worker-000004', 'rule': 'identical_json_repeat'},
                 'Expected the original Retail analysis formatting interruption')
        self.archive = _RetailContrastArchive(source, old)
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
