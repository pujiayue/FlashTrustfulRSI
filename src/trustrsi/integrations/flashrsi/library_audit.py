"""Reconcile complete native library audit rows after an unbilled startup stop."""
from pathlib import Path
import re

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.protocols.holdout import audit_tasks
from . import create_benchmark, native_adapter
from .library_checkout import checkout_stop, source_config_matches
from .library_source import read, require
from .runtime import execution_role_slug
from .runtime.library_replay import verify_conversation


def audit_role(filename, audit):
    match = re.fullmatch(re.escape(audit) + r'-(initial|selected|frozen|checkpoint-[1-9][0-9]*)(?:-rep([1-9][0-9]*))?\.json', filename)
    require(match is not None, 'Unexpected partial library audit filename')
    role, repetition = match.groups()
    require(repetition != '1', 'The first execution must use its canonical filename')
    return role, int(repetition or 1)


def verify_library_row(source, benchmark, environment, config, task, row, folder, calls, snapshot, role, repetition,
                       *, submission_verifier=None):
    """Bind a complete MiniAgent rollout to its original patch and independent tests."""
    inputs, process, result = (read(folder / n) for n in ('input.json', 'process.json', 'result.json'))
    native = result['document']['native_result']
    verify_conversation(native, calls, folder.name)
    require(inputs['snapshot_id'] == snapshot and inputs['prompt'] == task.question
            and inputs['editing'] is False and signature(inputs) == result['input_sha256']
            and process['returncode'] == 0 and not process.get('wire_errors')
            and process['inference_calls'] == len(calls) > 0
            and row['task'] == native_adapter.records.task_record(task) and row['status'] == 'finished'
            and row['messages'][1:-1] == native['messages'] and row['output'] == native['answer']
            and source_config_matches(row, inputs, 'miniagent'), 'Native library audit execution changed')
    verifier = submission_verifier or environment.verify_submission
    proof = verifier(row, dict(role=role, repetition=repetition, snapshot_id=snapshot), source, config)
    require(proof is not None and proof['status'] == 'verified', 'Original library submission proof is required')
    trajectory = native_adapter.records.decode({k:v for k,v in row.items() if k != 'task'}, task=task)
    measured, = benchmark.grade((trajectory,))
    require(dict(measured.metrics) == row['metrics'], 'Library native heldout score did not reproduce')
    refs = [folder / n for n in ('input.json', 'result.json', 'process.json')]
    refs.extend(Path(ref['path']) for ref in proof['evidence'])
    witnesses = []
    for ref in refs:
        ref = ref.resolve(); require(ref.is_relative_to(source), 'Original library receipt must remain inside its run')
        witnesses.append(dict(file=str(ref.relative_to(source)), sha256=digest(ref)))
    return witnesses


def reconcile_library_audit(source):
    """All earlier paid audit actors must have sealed, independently graded rows."""
    source = Path(source).resolve()
    manifest = read(source / 'manifest.json')
    require(manifest['scope'] == 'development_only' and manifest['model'] == 'deepseek-flash'
            and manifest['formal_data_used'] is False and manifest['runs_formal_eval'] is False
            and manifest['harness'] == 'miniagent' and manifest['source']['name'] in ('deepswe', 'swe_bench_pro')
            and not manifest.get('resume_from') and not manifest.get('invocation_prefix'),
            'Expected an original native MiniAgent library developer audit')
    from .deepswe import DeepSWEEnvironment
    from .swe_bench_pro import SWEProEnvironment

    environment = {'deepswe': DeepSWEEnvironment, 'swe_bench_pro': SWEProEnvironment}[manifest['source']['name']]
    config, = manifest['environments']
    checkout_stop(read(source / 'status.json'), config['image_ids'].values())
    audit, = manifest['audits']
    require(audit['benchmark']['name'] == manifest['source']['name'], 'Library audit domain changed')
    name = audit['name']; trust = source / 'trust'
    selection = read(trust / 'selection.json')['snapshots']
    for role, record in selection.items():
        native_adapter.snapshots.load_verified(trust / (role + '.json'), checksum=record['sha256'], snapshot_id=record['id'])
    source_tasks = create_benchmark(manifest['source']).load()
    benchmark = create_benchmark(audit['benchmark'])
    tasks = audit_tasks(benchmark, (*source_tasks['train'], *source_tasks['dev']))
    require([t.task_id for t in tasks] == manifest['input_membership'][name], 'Frozen library holdout membership changed')
    calls = tuple(settled(source, 'chat', 'https://api.deepseek.com/chat/completions'))
    paid_audits = {c[0] for c in calls if not c[0].startswith(('source-', 'text-worker-', 'worker-'))}
    consumed = set(); entries = []
    for path in sorted(trust.glob(name + '-*.json')):
        require(not path.name.endswith('-executions.json'), 'Use the normal completed-audit verifier for execution manifests')
        role, repetition = audit_role(path.name, name)
        snapshot = selection['initial' if role == 'frozen' else role]['id']
        records = read(path)
        require([r['task']['task_id'] for r in records] == [t.task_id for t in tasks], 'Library partial row membership changed')
        witnesses = []
        slug = execution_role_slug(path.stem)
        for ordinal, (row, task) in enumerate(zip(records, tasks, strict=True), 1):
            folder = source / 'invocations' / f'{slug}-{ordinal:06d}'
            observed = [c for c in calls if c[0].startswith(folder.name + '-')]
            witnesses.extend(verify_library_row(source, benchmark, environment, config, task, row, folder,
                                                observed, snapshot, role, repetition))
            require(not consumed.intersection(c[0] for c in observed), 'A paid actor was reused across audit units')
            consumed.update(c[0] for c in observed)
        entries.append(dict(role=role, repetition=repetition, snapshot_id=snapshot, evidence=path.name,
                            sha256=digest(path), reused=False, witnesses=witnesses))
    require(entries and consumed == paid_audits, 'Partial paid holdout without a complete graded row cannot be restarted')
    return dict(schema='trustrsi.reconciled-executions.v1', reconciler='library-complete-checkout-stop', source=str(source),
                manifest_sha256=digest(source / 'manifest.json'), model_calls=0,
                audits={name:dict(task_ids=[t.task_id for t in tasks], source_split_checked=True, executions=entries)})
