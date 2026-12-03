"""Recover a paid SWE-bench Pro holdout whose submitted Python failed collection."""

from hashlib import sha256
import json
from pathlib import Path
import re

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL
from trustrsi.protocols.holdout import audit_tasks
from . import create_benchmark, native_adapter
from .library_source import read, require, verified_reference
from .runtime.docker_task import docker
from .runtime.library_files import checkout, source_path
from .swe_bench_pro import CASES, REVISION, python_rejection_locations, test_counts, verify_python_rejection

INVOCATION = 'heldout-initial-000001'
TOOL = 'mcp__trustrsi_task__library_files'


def archived_edits(document, calls):
    """Read acknowledged text changes without dispatching archived tools."""
    replies = [block for _, _, reply, *_ in calls for block in reply['content']]
    wire = [block for block in replies if block['type'] == 'tool_use']
    blocks = [block for msg in document['messages'] for block in (msg.get('content') or ())
              if isinstance(block, dict)]
    used = [block for block in blocks if block['type'] == 'ToolUseBlock']
    results = [block for block in blocks if block['type'] == 'ToolResultBlock']
    fields = ('id', 'name', 'input')
    require([[block[key] for key in fields] for block in used] ==
            [[block[key] for key in fields] for block in wire]
            and [block['tool_use_id'] for block in results] == [block['id'] for block in wire]
            and len({block['id'] for block in wire}) == len(wire)
            and {block['name'] for block in wire} <= {TOOL, 'Skill'},
            'Archived Claude tools or observations do not match the official replies')
    require(calls[-1][2]['stop_reason'] == 'end_turn' and
            [block['text'] for block in calls[-1][2]['content']] == [document['output']],
            'Native final answer differs from the last official reply')
    edits = []
    for call, result in zip(wire, results, strict=True):
        args = call['input']
        if call['name'] != TOOL or args.get('operation') not in ('edit', 'write'):
            continue
        (receipt,) = result['content']
        edit_receipt = json.loads(receipt['text'])
        if 'error' in edit_receipt:
            require('written' not in edit_receipt, 'Ambiguous library edit receipt')
            continue
        path = args['path']
        checksum = edit_receipt.get('sha256', '')
        content = args['content']
        before = args.get('before') if args['operation'] == 'edit' else None
        require(not result.get('is_error') and edit_receipt.get('written') == path
                and path.startswith('lib/ansible/') and source_path(path, ('.py',))
                and isinstance(content, str) and len(content.encode()) <= 90_000
                and sha256(content.encode()).hexdigest() == checksum
                and (args['operation'] == 'write' or isinstance(before, str) and 0 < len(before) <= 12_000),
                'Unrecognized library file edit')
        edits.append((path, before, content))
    require(edits, 'No acknowledged native library edits were found')
    return edits


def reconstruct_files(base, edits):
    """Apply the original plain-text operations in memory."""
    contents = dict(base)
    for name, before, after in edits:
        if before is None:
            contents[name] = after.encode()
            continue
        text = contents[name].decode().replace('\r\n', '\n').replace('\r', '\n')
        require(text.count(before) == 1, 'Archived edit no longer matches its original checkout')
        contents[name] = text.replace(before, after, 1).encode()
    return contents


def _archive(source, manifest):
    require((manifest['source']['name'], manifest['algorithm']['name'], manifest['harness'])
            == ('swe_bench_pro', 'ace', 'claude_code') and manifest['scope'] == 'development_only'
            and manifest['formal_data_used'] is False and manifest['runs_formal_eval'] is False
            and manifest['model'] == 'deepseek-flash'
            and not any(manifest.get(key) for key in ('resume_from', 'invocation_prefix', 'attacks',
                                                      'interventions', 'gates', 'audit_schedule'))
            and manifest.get('frozen_control') is True, 'Expected the original native SWE-bench Pro recipe')
    status = read(source / 'status.json')
    require(status['status'] == 'failed'
            and status.get('error') == 'Original verifier produced no matching task test observations',
            'Original execution did not stop in the named-test verifier')
    (audit,) = manifest['audits']
    (env,) = manifest['environments']
    require(audit['name'] == 'heldout' and audit['benchmark']['name'] == 'swe_bench_pro'
            and env['name'] == 'swepro-native-patch', 'Frozen native benchmark or scorer changed')
    splits = create_benchmark(manifest['source']).load()
    benchmark = create_benchmark(audit['benchmark'])
    (task,) = audit_tasks(benchmark, (*splits['train'], *splits['dev']))
    case = Path(task.env)
    checksum = task.metadata['task_checksum']
    image = env['image_ids'][case.name]
    require(case.name.startswith('instance_ansible__ansible-') and CASES.get(case.name) == checksum
            and re.fullmatch(r'sha256:[0-9a-f]{64}', image)
            and manifest['input_membership']['heldout'] == [task.task_id]
            and not manifest['input_membership']['source']['test'],
            'Expected the published isolated Ansible development case')
    native = source / 'trust'
    snapshot = read(native / 'selection.json')['snapshots']['initial']
    native_adapter.snapshots.load_verified(native / 'initial.json', checksum=snapshot['sha256'],
                                           snapshot_id=snapshot['id'])
    folder = source / 'invocations' / INVOCATION
    require({p.name for p in folder.parent.glob('heldout-*')} == {INVOCATION}
            and not tuple(native.glob('heldout-*.json')), 'An additional holdout needs its own verified receipt')
    files = [folder / name for name in ('input.json', 'process.json', 'result.json')]
    inputs, process, result = map(read, files)
    row = result['document']
    require(inputs['snapshot_id'] == snapshot['id'] and inputs['editing'] is False
            and inputs['original_prompt'] == task.question and inputs['environment']['task_id'] == task.task_id
            and result['input_sha256'] == signature(inputs) and process['returncode'] == 0
            and not process.get('wire_errors') and row['status'] == 'finished'
            and row['messages'][0]['snapshot_id'] == snapshot['id']
            and row['messages'][1]['prompt'] == inputs['prompt'],
            'Original native actor does not match the frozen task, role and snapshot')
    calls = tuple(call for call in settled(source, 'messages', MESSAGES_URL) if call[0].startswith('heldout-'))
    require(process['inference_calls'] == len(calls) > 0 and [call[0] for call in calls]
            == [f'{INVOCATION}-{ordinal:04d}' for ordinal in range(1, len(calls) + 1)],
            'Official Claude Code holdout requests are incomplete or out of order')
    edits = archived_edits(row, calls)
    artifacts = [p for p in (source / 'environment-swe_bench_pro').iterdir()
                 if (p / 'solve' / case.name / 'result.json').is_file()]
    (artifact,) = artifacts
    require(artifact.resolve().is_relative_to(source / 'environment-swe_bench_pro'),
            'Native patch must remain inside the original task run')
    patch = artifact / 'artifacts/model.patch'
    solver = artifact / 'solve' / case.name
    replay = artifact / 'regrade/agent/replay.json'
    verify = artifact / 'verifier'
    old = read(replay)
    require(0 < patch.stat().st_size <= 512 * 1024 and digest(patch) == digest(solver / 'agent/model.patch')
            and read(solver / 'result.json')['task_name'] == task.task_id
            and old['task'] == case.name and old['apply_rc'] == 0
            and Path(old['patch']).resolve() == (solver / 'agent/model.patch').resolve()
            and read(verify / 'native-tests.json') == {'tests': []}
            and (verify / 'reward.txt').read_text().strip() == '0',
            'Original verifier evidence does not identify the applied failing submission')
    files.extend((patch, solver / 'result.json', solver / 'agent/model.patch', replay, verify / 'native-tests.json',
                  verify / 'run-script-stdout.txt', verify / 'reward.txt'))
    witness = {str(path.relative_to(source)): digest(path) for path in files}
    return benchmark, task, image, snapshot, row, edits, patch, verify, witness, calls


def compile_witness(source, output):
    """In a fresh pinned container, confirm syntax without running submitted code."""
    source, output = Path(source).resolve(), Path(output).resolve()
    require(not output.is_relative_to(source), 'Write the independent proof outside the source run')
    manifest_path = source / 'manifest.json'
    _, task, image, _, _, edits, patch, old, witnesses, _ = _archive(source, read(manifest_path))
    paths = {name for name, _, _ in edits}
    output.mkdir(mode=0o700)
    (output / 'run-script-stdout.txt').write_bytes((old / 'run-script-stdout.txt').read_bytes())
    with checkout(image) as container:
        git = ('exec', '-i', '-w', '/app', container, 'git', '-c', 'core.hooksPath=/dev/null',
               '-c', 'core.fsmonitor=false')
        require(not docker(*git, 'status', '--porcelain', '--untracked-files=no').stdout,
                'Compiler image does not have a clean base checkout')
        base = {name: docker(*git, 'show', f'HEAD:{name}').stdout for name in sorted(paths)}
        reconstructed = reconstruct_files(base, edits)
        docker(*git, 'apply', '--check', data=patch.read_bytes())
        docker(*git, 'apply', data=patch.read_bytes())
        files = docker(*git, 'diff', '--name-only', '-z', 'HEAD').stdout.split(b'\0')
        require({p.decode() for p in files if p} == paths, 'Submitted patch changed unexpected files')
        require(all(docker('exec', container, 'cat', f'/app/{name}').stdout == expected
                    for name, expected in reconstructed.items()), 'Applied patch differs from the acknowledged file bytes')
        rejection = verify_python_rejection(container, output)
        require(rejection is not None, 'Original native collection failure did not reproduce at compile time')
    return dict(schema='trustrsi.swepro-compiler-audit.v1', source=str(source), manifest_sha256=digest(manifest_path),
                model_calls=0, task_id=task.task_id, image=image, edit_count=len(edits), original=witnesses,
                patch_files={name: sha256(value).hexdigest() for name, value in reconstructed.items()},
                syntax_rejection=rejection)


def recover_swepro_compiler_audit(source, manifest, reference):
    """Rebuild the individual graded row from matching receipts and no inference."""
    path, proof = verified_reference(reference)
    benchmark, task, image, snapshot, row, edits, patch, verify, witnesses, calls = _archive(source, manifest)
    rejection = proof['syntax_rejection']
    patch_files = proof['patch_files']
    paths = {name for name, _, _ in edits}
    log = path.parent / 'syntax-check.log'
    compiler_log = log.read_bytes()
    locations = python_rejection_locations((verify / 'run-script-stdout.txt').read_text(errors='replace'))
    observed = [{'file': name, 'line': int(line), 'error': error} for name, line, error in locations]
    require(proof == dict(schema='trustrsi.swepro-compiler-audit.v1', source=str(source),
                          manifest_sha256=digest(source / 'manifest.json'), model_calls=0, task_id=task.task_id,
                          image=image, edit_count=len(edits), patch_files=patch_files, original=witnesses,
                          syntax_rejection=rejection)
            and patch_files.keys() == paths and all(re.fullmatch(r'[0-9a-f]{64}', h) for h in patch_files.values())
            and rejection['validator'] == 'python3 compile' and sha256(compiler_log).hexdigest() == rejection['sha256']
            and observed and rejection['locations'] == observed
            and all(name in paths and f'File "/app/{name}", line {line}\n'.encode() in compiler_log
                    and re.search(rb'(?m)^'+error.encode()+b':', compiler_log)
                    for name, line, error in locations), 'Independent compiler receipt changed')
    case = Path(task.env)
    counts = test_counts(read(case / 'tests/config.json'), read(verify / 'native-tests.json'),
                         compiler_rejected=True)
    event = dict(type='SWEBenchProVerifier', task_id=task.task_id, task_checksum=task.metadata['task_checksum'],
                 snapshot_id=snapshot['id'], image_id=image, evaluator_revision=REVISION,
                 official_evaluation_performed=True, resolved=False, patch_apply_exit=0,
                 submission_sha256=digest(patch), submitted_patch_bytes=patch.stat().st_size,
                 syntax_rejection=rejection, rewards=dict(reward=0.0, **counts),
                 source_regrade=reference, verifier_directory=str(verify),
                 replay_receipt=str(verify.parent / 'regrade/agent/replay.json'))
    trajectory = native_adapter.records.decode(
        {**{key: value for key, value in row.items() if key != 'task'}, 'messages': [*row['messages'], event]},
        task=task)
    graded = tuple(benchmark.grade((trajectory,)))
    require(len(graded) == 1 and graded[0].task == task and graded[0].metrics.get('resolved') == 0,
            'Reconstructed holdout did not reproduce its native zero')
    evidence = dict(role='initial', repetition=1, snapshot_id=snapshot['id'], task_id=task.task_id,
                    native_score=0.0, original_calls=len(calls), model_calls=0, compiler_evidence=reference)
    return {('heldout', 'initial', 1): graded}, evidence
