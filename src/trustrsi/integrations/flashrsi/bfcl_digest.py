"""Recover BFCL source observations and a lexically misquoted RRSI digest."""

from collections import deque
from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.evidence.worker_reply import SealedWorkerReply, _unique_fields
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.metrics.t1.efficiency import USAGE_FIELDS, usage_value
from trustrsi.provider import write_json

from .bfcl_balance import BFCLBalanceFirstCall
from .bfcl_receipts import (
    _CHAT, _CONTINUED_USER_TURN, _FIRST_USER_TURN, _original_prompt, _read, _require,
    _verify_rejected_tools, replay_simulator,
)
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
                 rejection=None, rejected_state="invalid_response", trace_offset=0):
        self.source = source
        self.origin = initial_origin
        self.snapshot = native_adapter.snapshots.load_verified(source/'trust/initial.json').id
        self.benchmark = create_benchmark(manifest['source'])
        splits = self.benchmark.load()
        self.tasks = {row.task_id: row for split in ('train', 'dev') for row in splits[split]}
        self.config, = manifest['environments']
        directory = source/'trust/native/trajectories'
        paths = sorted(path for label in trace_labels for path in directory.glob(f'*-{label}.json'))
        self.rows = [(path, row) for path in paths for row in _read(path)['trajectories']][trace_offset:]
        self.ready = deque()
        self.proofs = []
        self.inference = tuple(settled(source, 'chat', _CHAT,
                                       witnessed_rejection=rejection, rejected_state=rejected_state))
        self.origin_calls = () if initial_origin is None else tuple(settled(
            initial_origin.source, 'chat', _CHAT,
            witnessed_rejection='source-000001-0003', rejected_state='http_error',
        ))
        self.redacted_shell = {"openclaw": "exec", "opencode": "bash"}.get(manifest["harness"])

    def _checked_invocation(self, path, process, billed, *, original_episode=False):
        files = [path/name for name in ('input.json', 'process.json', 'result.json')]
        inputs, _, result = map(_read, files)
        calls = [item for item in self.inference if item[0].startswith(path.name+'-')]
        _require(billed == len(calls) > 0, "BFCL native source and provider ledgers disagree")
        if original_episode and self.origin_calls:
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
                 and signature(inputs) == result['input_sha256'] and document['status'] == 'finished',
                 'The BFCL source process or official request sequence changed')
        _verify_rejected_tools(process['wire_errors'], calls, redacted_shell=self.redacted_shell)
        return inputs, document, files

    def confirm_paid_invocation(self, path, process, billed):
        self._confirm_episode(((path, process, billed),))

    def _confirm_episode(self, entries):
        position = len(self.proofs)
        _require(position < len(self.rows), 'Missing sealed BFCL trajectory for the retained invocations')
        file, row = self.rows[position]
        checked = [self._checked_invocation(path, process, billed, original_episode=position == index == 0)
                   for index, (path, process, billed) in enumerate(entries)]
        episode = self.source/'environment-bfcl'/f'{position+1:06d}.json'
        archive = _read(episode)
        event = archive['event']
        task = self.tasks[event['task_id']]
        turns = tuple((inputs, document['output']) for inputs, document, _ in checked)
        documents = [document for _, document, _ in checked]
        messages = [message for document in documents
                    for message in (row['messages'][0], *document['messages'])
                    if message.get('type') != 'BFCLVerifier']
        usage = documents[-1]['usage']
        if len(documents) > 1:
            runs = [SimpleNamespace(usage=document['usage'], messages=document['messages'])
                    for document in documents]
            usage = {}
            for field in USAGE_FIELDS:
                values = [usage_value(run, field) for run in runs]
                if None not in values:
                    usage[field] = sum(values)
        _require(archive['status'] == 'completed' and row['status'] == 'finished'
                 and len(documents)-1 <= len(archive['handoffs']) <= len(documents)
                 and event['task_checksum'] == task.metadata['task_checksum']
                 and row['task'] == native_adapter.records.task_record(task)
                 and event['snapshot_id'] == self.snapshot
                 and all(inputs['snapshot_id'] == self.snapshot and inputs['environment'] == archive['runtime']
                         for inputs, _ in turns)
                 and row['output'] == documents[-1]['output'] and row['usage'] == usage
                 and row['messages'] == [*messages, *archive['handoffs'], *archive['tools'], event],
                 'BFCL trajectory is not bound to its native environment and snapshot')
        replay_simulator(self.benchmark, task, self.config, archive, turns[0][0], turns=turns)
        trajectory = native_adapter.records.decode({k: v for k, v in row.items() if k != 'task'}, task=task)
        graded, = self.benchmark.grade((trajectory,))
        _require(graded.metrics == row['metrics'], 'The archived BFCL score did not reproduce')
        self.ready.append((task, graded))
        paths = [path for _, _, files in checked for path in files]
        proof = {'task_id': task.task_id, 'scores': row['metrics'], 'invocation': entries[0][0].name,
                 'files': {str(path.relative_to(self.source)): digest(path) for path in (*paths, file, episode)}}
        if len(entries) > 1:
            proof['invocations'] = [path.name for path, _, _ in entries]
        self.proofs.append(proof)

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                boundary = getattr(self, "budget_boundary", None)
                if boundary is not None and not boundary.used and task.task_id != boundary.task_id:
                    raise ValueError("BFCL continuation changed the interrupted simulator task")
                return await runtime(agent, task)
            expected, trajectory = self.ready.popleft()
            _require(expected == task and agent.snapshot.id == self.snapshot,
                     'BFCL source replay changed the archived task or snapshot')
            return trajectory

        return run

    def extend(self, run, _recipe, calls, extension):
        """Regrade the new BFCL conversations before restoring the interrupted editor."""
        manifest = _read(run / "manifest.json")
        _require((manifest['algorithm']['name'], manifest['harness'], manifest['source']['name'])
                 == ("modular_rsi", "opencode", "bfcl"), "Unexpected BFCL continuation profile")
        sources = sorted((run / "invocations").glob("source-*"))
        rejection = None
        if extension.get("bfcl_source_budget") is True:
            from .bfcl_source_budget import BFCLBudgetTail

            _require(set(extension) == {"directory", "manifest_sha256", "preceding", "bfcl_source_budget",
                                        "terminal_source", "source_result_sha256", "episode_sha256"},
                     "Unexpected BFCL source budget settings")
            partial = sources.pop()
            episode = max((run / "environment-bfcl").glob("*.json"))
            states = calls.pop(partial.name, ())
            _require(set(states) == {"success"} and partial.name == extension["terminal_source"]
                     and digest(partial / "result.json") == extension["source_result_sha256"]
                     and digest(episode) == extension["episode_sha256"],
                     "The BFCL source prefix must have only sealed settled replies")
            self.budget_boundary = BFCLBudgetTail(run, partial, episode, manifest, invocation="source-000001")
            _require(len(states) == len(self.budget_boundary.replies), "The BFCL source provider counts differ")
        else:
            terminal = max(p.name for p in (run / "invocations").glob("worker-*"))
            editor = run / "invocations" / terminal
            _require(set(extension) - {"preceding"} == {"directory", "manifest_sha256", "terminal_editor",
                                                       "editor_result_sha256", "withhold_full_file_write"}
                     and extension['withhold_full_file_write'] is True and extension['terminal_editor'] == terminal
                     and _original_prompt(_read(editor / "input.json")).startswith("[ModularRSI: edit]")
                     and digest(editor / "result.json") == extension['editor_result_sha256'],
                     "Expected a sealed BFCL editor and unchanged original tasks")
            rejected = _read(editor / "process.json")['inference_calls']
            rejection = f"{terminal}-{rejected:04d}"
        contrasts = sorted((run / "trust/native/trajectories").glob("*-contrast.json"))
        original = [(path.name, digest(path)) for path, _ in self.rows]
        _require([(path.name, digest(path)) for path in contrasts[:len(original)]] == original,
                 "The inherited BFCL source grades changed")
        continued = type(self)(run, manifest, trace_labels=("contrast",), trace_offset=len(original),
                               rejection=rejection)
        _require(continued.snapshot == self.snapshot and sources and continued.rows,
                 "BFCL continuation changed the source snapshot or omitted a grade")
        episodes = []
        for source in sources:
            states = calls.pop(source.name, ())
            _require(set(states) == {"success"}, "BFCL readback must use settled source calls")
            prompt = _original_prompt(_read(source / "input.json"))
            if prompt.startswith(_FIRST_USER_TURN):
                episodes.append([])
            else:
                _require(episodes and prompt.startswith(_CONTINUED_USER_TURN), "Unexpected BFCL source turn")
            episodes[-1].append((source, _read(source / "process.json"), len(states)))
        _require(len(episodes) == len(continued.rows), "Each BFCL source conversation needs its original grade")
        for entries in episodes:
            continued._confirm_episode(entries)
        self.rows.extend(continued.rows)
        self.ready.extend(continued.ready)
        self.proofs.extend({**proof, "source": str(run)} for proof in continued.proofs)
        return ()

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
