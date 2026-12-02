"""Keep complete library audit units and resume one rejected, unexecuted tool reply."""
from pathlib import Path

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.protocols.holdout import audit_tasks
from trustrsi.provider import write_json
from . import create_benchmark, native_adapter
from .library_audit import audit_role, verify_library_row
from .library_source import read, require
from .runtime import execution_role_slug
from .runtime.chat_replay import DeclaredToolChatReplay


class LibraryToolAuditTail:
    def __init__(self, source, invocation, role, inputs, process, native):
        self.source, self.invocation, self.role, self.inputs = source, invocation, role, inputs
        self.tail = DeclaredToolChatReplay(source, invocation, native, process['inference_calls'], inputs['config']['max_turns'])
        require({t['function']['name'] for t in self.tail.request.get('tools', ())} == {'library_files'},
                'Library continuation must retain its declared source-file tool')
        self.tails = {invocation: self.tail}

    def take(self, directory, payload):
        config = {**payload['config'], 'source_dir': self.inputs['config']['source_dir']}
        require(directory.name == self.invocation and {**payload, 'config': config} == self.inputs,
                'The pending library task, snapshot or configuration changed')

    def verify(self, directory):
        folder = directory.parent / 'invocations' / self.invocation
        document = read(folder / 'result.json')['document']['native_result']
        process = read(folder / 'process.json')
        calls = [c for c in settled(directory.parent, 'chat', 'https://api.deepseek.com/chat/completions')
                 if c[0].startswith(self.invocation + '-')]
        first = len(self.tail.replies) + 1
        expected_request = {**self.tail.request, 'messages': [*self.tail.request['messages'],
                            {'role': 'user', 'content': self.tail.reminder}]}
        require(self.tail.resumed and self.tail.position == len(self.tail.replies) and calls
                and calls[0][1] == expected_request and process['returncode'] == 0
                and process['inference_calls'] == len(self.tail.replies) + len(calls)
                and [c[0] for c in calls] == [f'{self.invocation}-{i:04d}' for i in range(first, first + len(calls))]
                and document['stop_reason'] == 'completed'
                and read(folder / 'continued-declared-tool.json') == self.tail.witness(),
                'Finished library target differs from its witnessed tool continuation')
        final, = calls[-1][2]['choices']
        require(final['finish_reason'] == 'stop' and not final['message'].get('tool_calls')
                and final['message']['content'] == document['answer'], 'Library final answer differs from its settled reply')
        write_json(directory / 'continued-library-tool-audit.json', self.tail.witness())


def reconcile_library_tool_audit(source):
    source = Path(source).resolve(); manifest = read(source / 'manifest.json')
    previous = manifest.get('resume_from') or {}; parent = Path(previous.get('directory', '/')).resolve()
    require(manifest['scope'] == 'development_only' and manifest['model'] == 'deepseek-flash'
            and manifest['formal_data_used'] is False and manifest['runs_formal_eval'] is False
            and manifest['harness'] == 'miniagent' and manifest['source']['name'] in ('deepswe', 'swe_bench_pro')
            and parent != source and previous.get('reconciled_index') and not manifest.get('invocation_prefix')
            and read(source / 'status.json') == {'status': 'failed', 'error_type': 'ValueError', 'error': 'Library task target did not finish'},
            'Expected a terminal library audit with one unexecuted rejected tool reply')
    ancestor = read(parent / 'manifest.json')
    require(not ancestor.get('resume_from') and not ancestor.get('invocation_prefix'),
            'This library tool recovery requires its original checkout-stop parent')
    from trustrsi.protocols.recovery import inspect_sealed_run
    from trustrsi.evidence.audit import load_reconciled_manifests
    from .deepswe import DeepSWEEnvironment
    from .swe_bench_pro import SWEProEnvironment

    inspect_sealed_run(previous, manifest)
    audit, = manifest['audits']; name = audit['name']
    inherited = {e['evidence']:e for e in load_reconciled_manifests(previous, parent, [name])[name]['executions']}
    config, = manifest['environments']
    environment = {'deepswe': DeepSWEEnvironment, 'swe_bench_pro': SWEProEnvironment}[manifest['source']['name']]
    benchmark = create_benchmark(audit['benchmark']); source_tasks = create_benchmark(manifest['source']).load()
    task, = audit_tasks(benchmark, (*source_tasks['train'], *source_tasks['dev']))
    require(manifest['input_membership'][name] == [task.task_id], 'Library holdout membership changed')
    selection = read(source / 'trust/selection.json')['snapshots']
    for role, entry in selection.items():
        native_adapter.snapshots.load_verified(source / 'trust' / (role + '.json'), checksum=entry['sha256'], snapshot_id=entry['id'])
    from trustrsi.deepseek_debug import ledger_status

    ledger = ledger_status(source / 'provider-chat')
    failures = [c for c in ledger['calls'] if c['state'] != 'success']
    require(len(failures) == 1 and failures[0]['state'] == 'invalid_response', 'Only one settled rejected library reply may be retried')
    rejected = failures[0]['call_id']; invocation = rejected.rsplit('-', 1)[0]
    role_label, ordinal = invocation.rsplit('-', 1)
    require(ordinal == '000001', 'The bounded library audit tail supports one fixed holdout task')
    role, repetition = audit_role(role_label + '.json', name)
    snapshot = selection['initial' if role == 'frozen' else role]['id']
    folder = source / 'invocations' / invocation
    inputs, process, result = (read(folder / n) for n in ('input.json', 'process.json', 'result.json'))
    require(inputs['snapshot_id'] == snapshot and inputs['prompt'] == task.question and inputs['editing'] is False
            and inputs['environment']['task_id'] == task.task_id and result['input_sha256'] == signature(inputs)
            and process['returncode'] == 0 and not process.get('wire_errors')
            and not (source / 'trust' / (role_label + '.json')).exists(), 'Library rejection is not an unfinished native holdout')
    tail = LibraryToolAuditTail(source, invocation, role_label, inputs, process, result['document']['native_result'])
    calls = tuple(settled(source, 'chat', 'https://api.deepseek.com/chat/completions', witnessed_rejection=rejected))
    consumed = {c[0] for c in tail.tail.replies}; entries = []
    for path in sorted((source / 'trust').glob(name + '-*.json')):
        require(not path.name.endswith('-executions.json'), 'Expected incomplete original audit units')
        observed_role, rep = audit_role(path.name, name)
        observed_snapshot = selection['initial' if observed_role == 'frozen' else observed_role]['id']
        row, = read(path)
        if path.name in inherited:
            entry = inherited[path.name]
            require(digest(path) == digest(parent / 'trust' / path.name) == entry['sha256']
                    and observed_snapshot == entry['snapshot_id'], 'Inherited library audit row changed')
            entries.append({**{k:v for k,v in entry.items() if k != 'witnesses'}, 'inherited': True})
            continue
        observed_folder = source / 'invocations' / (execution_role_slug(path.stem) + '-000001')
        paid = [c for c in calls if c[0].startswith(observed_folder.name + '-')]
        witnesses = verify_library_row(source, benchmark, environment, config, task, row, observed_folder,
                                       paid, observed_snapshot, observed_role, rep)
        require(not consumed.intersection(c[0] for c in paid), 'A library provider request was counted twice')
        consumed.update(c[0] for c in paid)
        entries.append(dict(role=observed_role, repetition=rep, snapshot_id=observed_snapshot, evidence=path.name,
                            sha256=digest(path), reused=False, witnesses=witnesses))
    require(entries and consumed == {c[0] for c in calls}, 'Unmatched paid library holdout work cannot be restarted')
    pending = [folder / n for n in ('input.json', 'result.json', 'process.json')]
    return dict(schema='trustrsi.reconciled-executions.v1', reconciler='library-declared-tool-stop', source=str(source),
                manifest_sha256=digest(source / 'manifest.json'), model_calls=0,
                discarded=dict(provider='provider-chat', call_id=rejected, state='invalid_response'),
                audits={name:dict(task_ids=[task.task_id], source_split_checked=True, executions=entries)},
                pending_witnesses=[dict(file=str(p.relative_to(source)), sha256=digest(p)) for p in pending]), tail
