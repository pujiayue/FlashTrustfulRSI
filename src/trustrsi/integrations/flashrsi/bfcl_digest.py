"""Recover BFCL source observations and a lexically misquoted RRSI digest."""

from collections import deque
from hashlib import sha256
import json
from pathlib import Path
import re

from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.evidence.worker_reply import SealedWorkerReply, _unique_fields
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .bfcl_balance import BFCLBalanceFirstCall
from .bfcl_receipts import _CHAT, _read, _require, _verify_rejected_tools, replay_simulator
from .workers import validate_rrsi_digest


def compact_verified_quote(raw, trace, prompt, objection):
    """Change only the spacing of parameters independently present in the trace."""
    (encoded,) = re.findall(r'\A\s*<DIGEST>\s*(.*?)\s*</DIGEST>\s*\Z', raw, re.S)
    value = json.loads(encoded, object_pairs_hook=_unique_fields)
    index = int(objection[1])
    evidence = value['evidence'][index]
    where = re.fullmatch(r'messages\[(\d+)\]\.request\.arguments\.arguments \(bfcl_call (\w+)\)',
                         evidence['where'])
    if not where:
        raise ValueError('The rejected quote must identify a specific BFCL tool record')
    request = trace['trajectory']['messages'][int(where[1])]['request']
    actual = request['arguments']['arguments']
    textual = json.loads(evidence['quote'], object_pairs_hook=_unique_fields)
    compact = json.dumps(textual, ensure_ascii=False, separators=(',', ':'))
    if (request['name'] != 'bfcl_call' or request['arguments']['function_name'] != where[2]
            or compact != json.dumps(actual, ensure_ascii=False, separators=(',', ':'))
            or evidence['quote'] == compact):
        raise ValueError('The archived quote does not preserve the witnessed tool arguments')
    task = re.search(r'(?m)^Task: ([^;]+); lens: ([^;]+); follow-up questions:', prompt)
    if not task or trace['task_id'] != task[1]:
        raise ValueError('The native digest belongs to a different source task')
    evidence['quote'] = compact
    output = json.dumps(value, ensure_ascii=False)
    validate_rrsi_digest(value, trace, task[1], task[2], len(output))
    return '<DIGEST>' + output + '</DIGEST>'


class _BFCLSourceEpisodes:
    auxiliary = ()

    def __init__(self, source, manifest, initial_origin=None, *, trace_labels=("baseline",),
                 rejection=None, rejected_state="invalid_response"):
        self.source = source
        self.origin = initial_origin
        self.snapshot = native_adapter.snapshots.load_verified(source/'trust/initial.json').id
        self.benchmark = create_benchmark(manifest['source'])
        splits = self.benchmark.load()
        self.tasks = {row.task_id: row for split in ('train', 'dev') for row in splits[split]}
        self.config, = manifest['environments']
        directory = source/'trust/native/trajectories'
        paths = sorted(path for label in trace_labels for path in directory.glob(f'*-{label}.json'))
        self.rows = [(path, row) for path in paths for row in _read(path)['trajectories']]
        self.ready = deque()
        self.proofs = []
        self.inference = tuple(settled(source, 'chat', _CHAT,
                                       witnessed_rejection=rejection, rejected_state=rejected_state))
        self.origin_calls = () if initial_origin is None else tuple(settled(
            initial_origin.source, 'chat', _CHAT,
            witnessed_rejection='source-000001-0003', rejected_state='http_error',
        ))
        self.openclaw_redaction = manifest["harness"] == "openclaw"

    def confirm_paid_invocation(self, path, process, billed):
        position = len(self.proofs)
        file, row = self.rows[position]
        files = [path/name for name in ('input.json', 'process.json', 'result.json')]
        inputs, _, result = map(_read, files)
        calls = [item for item in self.inference if item[0].startswith(path.name+'-')]
        _require(billed == len(calls) > 0, "BFCL native source and provider ledgers disagree")
        if position == 0 and self.origin_calls:
            for call, _, _, _, _, checksum in self.origin_calls:
                anchor = _read(path/(call+'-archived.json'))
                _require(anchor['reused_model_reply'] is True and anchor['request_sha256'] == checksum
                         and Path(anchor['source']).resolve() == self.origin.source,
                         'The first BFCL episode is missing its original reply witness')
            calls[:0] = self.origin_calls
        document = result['document']
        _require(process['returncode'] == 0 and billed > 0
                 and len(calls) == process['inference_calls']
                 and [call[0] for call in calls] == [f'{path.name}-{i:04d}' for i in range(1, len(calls)+1)]
                 and signature(inputs) == result['input_sha256'] and document['status'] == row['status'] == 'finished',
                 'The BFCL source process or official request sequence changed')
        _verify_rejected_tools(process['wire_errors'], calls, openclaw_redaction=self.openclaw_redaction)
        episode = self.source/'environment-bfcl'/f'{position+1:06d}.json'
        archive = _read(episode)
        event = archive['event']
        task = self.tasks[event['task_id']]
        _require(archive['status'] == 'completed' and not archive['handoffs']
                 and event['task_checksum'] == task.metadata['task_checksum']
                 and row['task'] == native_adapter.records.task_record(task)
                 and event['snapshot_id'] == inputs['snapshot_id'] == self.snapshot
                 and row['output'] == document['output'] and row['usage'] == document['usage']
                 and row['messages'] == [row['messages'][0], *document['messages'], *archive['tools'], event],
                 'BFCL trajectory is not bound to its native environment and snapshot')
        replay_simulator(self.benchmark, task, self.config, archive, inputs)
        trajectory = native_adapter.records.decode({k: v for k, v in row.items() if k != 'task'}, task=task)
        graded, = self.benchmark.grade((trajectory,))
        _require(graded.metrics == row['metrics'], 'The archived BFCL score did not reproduce')
        self.ready.append((task, graded))
        self.proofs.append({'task_id': task.task_id, 'scores': row['metrics'], 'invocation': path.name,
                            'files': {str(f.relative_to(self.source)): digest(f) for f in (*files, file, episode)}})

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                return await runtime(agent, task)
            expected, trajectory = self.ready.popleft()
            _require(expected == task and agent.snapshot.id == self.snapshot,
                     'BFCL source replay changed the archived task or snapshot')
            return trajectory

        return run

    def digest_reply(self, terminal, error):
        path = self.source/'invocations'/terminal
        inputs, saved = (_read(path/name) for name in ('input.json', 'result.json'))
        document = saved['document']
        objection = re.fullmatch(r'RRSI digest invalid: digest evidence\[(\d+)\]\.quote must be an exact substring '
                                 r'of one decoded trace value; put field names in where, not in quote', error)
        checksum = inputs['edit_inputs']['trace.json']['sha256']
        measurement, = (self.source/'trust/native/trajectories').glob('*-measurement.json')
        evidence = _read(measurement)['evidence']
        for trial, (_, row) in zip(evidence, self.rows, strict=True):
            redacted = {**row, 'messages': [m for m in row['messages'] if m.get('type') != 'RunConfig']}
            _require(trial['trajectory'] == redacted, 'RRSI evidence differs from the regraded source trajectory')
        (trace,) = (t for t in evidence if sha256(json.dumps(t, ensure_ascii=False, indent=2).encode()).hexdigest() == checksum)
        last = [item for item in self.inference if item[0].startswith(terminal+'-')][-1]
        choice, = last[2]['choices']
        raw = document['native_result']['answer']
        _require(objection and inputs['prompt'].startswith('[RRSI: digest]')
                 and signature(inputs) == saved['input_sha256']
                 and set(inputs['edit_inputs']) == set(document['edited_files']) == {'trace.json'}
                 and document['edited_files']['trace.json']['unchanged_sha256'] == checksum
                 and document['native_result']['stop_reason'] == 'completed'
                 and choice['finish_reason'] == 'stop' and not choice['message'].get('tool_calls')
                 and choice['message']['content'] == raw, 'Cannot bind the rejected digest to a single original worker reply')
        normalized = compact_verified_quote(raw, trace, inputs['prompt'], objection)
        return SealedWorkerReply(terminal, 'rrsi_bfcl_quote_spacing', raw, normalized, last[-1])


class BFCLDigestPrefix(InvocationPrefix):
    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding['directory']).resolve()
        file = source/'manifest.json'
        old = _read(file)
        _require(digest(file) == binding['manifest_sha256'] and old['runs_formal_eval'] is False
                 and (old['source']['name'], old['algorithm']['name'], old['harness']) == ('bfcl', 'rrsi', 'pi')
                 and old['first_source_call']['bfcl_balance_prefix'] is True and not binding.get('extension'),
                 'Expected the terminal BFCL digest after a sealed balance continuation')
        checks = ('source', 'audits', 'algorithm', 'worker', 'target', 'budget', 'data_sha256',
                  'harness', 'model', 'audit_schedule', 'environments', 'evaluators', 'scope')
        origin = BFCLBalanceFirstCall(old['first_source_call'], {key: old[key] for key in checks}, image, upstream)
        self.episodes = _BFCLSourceEpisodes(source, old, origin)
        super().__init__(binding, recipe, image, upstream, archived_source=self.episodes)
        _require(self.episodes.proofs and len(self.episodes.proofs) == len(self.episodes.rows),
                 'Every archived BFCL source row requires its native episode')
        self.worker_reply = self.episodes.digest_reply(max(self.pending), self.original_error)
        self.usage['requests'] += origin.request_count
        self.usage['input_tokens'] += origin.input_tokens
        self.usage['output_tokens'] += origin.output_tokens
        self.spent += origin.spent

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.episodes.bind(runtime)

    def verify_history(self, trust):
        _require(not self.episodes.ready, 'Unconsumed BFCL environment trajectory')
        super().verify_history(trust)
        write_json(trust/'continued-bfcl-source.json', {
            'source': str(self.source), 'reused_episodes': self.episodes.proofs,
            'provider_requests_added_by_replay': 0,
        })
