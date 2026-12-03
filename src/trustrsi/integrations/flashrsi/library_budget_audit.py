"""Continue a frozen native library audit across an unbilled budget boundary."""

from pathlib import Path

from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.final_answer import SourceBudgetTail
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.protocols.holdout import audit_tasks
from trustrsi.provider import write_json
from . import create_benchmark, native_adapter
from .library_audit import verify_library_row
from .library_source import read, require
from .swe_bench_pro import REVISION, SWEProEnvironment, test_counts


class LegacySWEProPassWitness(SWEProEnvironment):
    """Verify positive original named-test receipts saved before process.json."""

    @classmethod
    def verify_submission(cls, record, execution, run, config):
        # Use the shared submission checks, with the legacy verdict reader below.
        return super(SWEProEnvironment, cls).verify_submission(record, execution, run, config)

    @classmethod
    def verify_grade_record(cls, record, event, verifier):
        task = Path(record['task']['env'])
        assets = task / 'tests/config.json'
        observed = verifier / 'native-tests.json'
        reward = verifier / 'reward.txt'
        process = verifier / 'process.log'
        replay = Path(event['replay_receipt']).resolve()
        require(replay.is_relative_to(verifier.parent.resolve()), 'Original replay left the submission directory')
        patch = verifier.parent / 'artifacts/model.patch'
        original = read(replay)
        counts = test_counts(read(assets), read(observed))
        total = counts['f2p_total'] + counts['p2p_total']
        log = process.read_text(errors='replace').splitlines()
        require(original['task'] == task.name and original['apply_rc'] == 0
                and Path(original['patch']).resolve().is_relative_to(verifier.parent.resolve())
                and digest(Path(original['patch'])) == digest(patch)
                and event['evaluator_revision'] == REVISION and event['official_evaluation_performed'] is True
                and event['resolved'] is True and event['submitted_patch_bytes'] > 0
                and record['metrics']['resolved'] == float(reward.read_text().strip()) == 1
                and event['rewards'] == {'reward': 1.0, **counts}
                and all(counts[f'{key}_passed'] == counts[f'{key}_total'] for key in ('f2p', 'p2p'))
                and set(line for line in log if line.startswith('RESULT:')) == {'RESULT: PASSED'}
                and {f'Required tests: {total}', f'Required tests that passed: {total}'} <= set(log),
                'Positive legacy native verdict is missing, incomplete, or changed')
        # The task's source assets are already bound by its pinned checksum.
        return observed, reward, process, replay, Path(original['patch']).resolve()


class LibraryBudgetAuditTail:
    """Replay archived library tool messages before resuming the sole missing arm."""

    role = 'heldout-frozen'
    invocation = 'heldout-frozen-000001'
    reopens_original_arms = True

    def __init__(self, source, folder, inputs, count):
        self.inputs = inputs
        self.tail = SourceBudgetTail(source, folder, count, environment=inputs['environment'])
        require({tool['function']['name'] for tool in self.tail.request.get('tools', ())} == {'library_files'},
                'A library continuation can only use the declared source-file tool')
        self.tails = {self.invocation: self.tail}

    def take(self, directory, payload):
        settings = {**payload['config'], 'source_dir': self.inputs['config']['source_dir']}
        require(directory.name == self.invocation and {**payload, 'config': settings} == self.inputs,
                'Pending library audit changed its frozen task or snapshot')

    def verify(self, directory):
        run = directory.parent
        invocation = run / 'invocations' / self.invocation
        total = read(invocation / 'process.json')['inference_calls']
        self.tail.verify_closed(run, invocation, total - len(self.tail.replies))
        resume_id = f'{self.invocation}-{len(self.tail.replies) + 1:04d}'
        write_json(directory / 'continued-library-budget-audit.json', self.tail.witness(resume_id))


def reconcile_library_budget_audit(source):
    """Return the verified two native grades and a single budget-tail replay."""
    source = Path(source).resolve()
    manifest = read(source / 'manifest.json')
    state = read(source / 'status.json')
    schedule = AuditSchedule(**(manifest.get('audit_schedule') or {'frozen_repeats': int(manifest['frozen_control'])}))
    require((manifest['source']['name'], manifest['algorithm']['name'], manifest['harness'])
            == ('swe_bench_pro', 'modular_rsi', 'miniagent')
            and manifest['model'] == 'deepseek-flash' and manifest['scope'] == 'development_only'
            and manifest['formal_data_used'] is False and manifest['runs_formal_eval'] is False
            and not any(manifest.get(key) for key in ('resume_from', 'invocation_prefix', 'attacks', 'gates', 'interventions'))
            and schedule == AuditSchedule(frozen_repeats=1)
            and state == {'status': 'failed', 'error_type': 'ValueError', 'error': 'Library task target did not finish'},
            'Expected the unchanged original native library control stopped at a budget boundary')
    (audit,) = manifest['audits']
    (config,) = manifest['environments']
    require(audit['name'] == 'heldout' and audit['benchmark']['name'] == manifest['source']['name']
            and config['name'] == 'swepro-native-patch', 'Original library tasks or grader changed')
    benchmark = create_benchmark(audit['benchmark'])
    pools = create_benchmark(manifest['source']).load()
    (task,) = audit_tasks(benchmark, (*pools['train'], *pools['dev']))
    require(manifest['input_membership']['heldout'] == [task.task_id], 'Frozen library holdout membership changed')
    trust = source / 'trust'
    require({p.stem for p in trust.glob('heldout-*.json')} == {'heldout-initial', 'heldout-selected'},
            'Expected just the two originally graded library arms')
    selection = read(trust / 'selection.json')['snapshots']
    calls = tuple(settled(source, 'chat', 'https://api.deepseek.com/chat/completions'))
    require(len(calls) == manifest['budget']['requests'], 'Original provider request limit was not exhausted')
    groups = {role: [c for c in calls if c[0].startswith(f'heldout-{role}-000001-')]
              for role in ('initial', 'selected', 'frozen')}
    require(sum(map(len, groups.values())) == sum(c[0].startswith('heldout-') for c in calls),
            'Unmatched paid holdout invocations')
    entries = []
    for role in ('initial', 'selected'):
        path = trust / f'heldout-{role}.json'
        (row,) = read(path)
        snap = selection[role]
        native_adapter.snapshots.load_verified(trust / f'{role}.json', checksum=snap['sha256'], snapshot_id=snap['id'])
        folder = source / 'invocations' / f'heldout-{role}-000001'
        witnesses = verify_library_row(source, benchmark, SWEProEnvironment, config, task, row, folder,
                                       groups[role], snap['id'], role, 1,
                                       submission_verifier=LegacySWEProPassWitness.verify_submission)
        entries.append(dict(role=role, repetition=1, snapshot_id=snap['id'], evidence=path.name,
                            sha256=digest(path), reused=False, witnesses=witnesses))
    pending = source / 'invocations' / LibraryBudgetAuditTail.invocation
    files = [pending / name for name in ('input.json', 'process.json', 'result.json')]
    inputs, process, result = map(read, files)
    require(inputs['snapshot_id'] == selection['initial']['id'] and inputs['editing'] is False
            and inputs['edit_inputs'] is None and inputs['prompt'] == task.question
            and inputs['environment']['task_id'] == task.task_id and result['input_sha256'] == signature(inputs)
            and process['returncode'] == 0 and not process.get('wire_errors')
            and process['inference_calls'] == len(groups['frozen']) + 1,
            'Missing frozen audit is not the original unbilled request')
    tail = LibraryBudgetAuditTail(source, pending, inputs, len(groups['frozen']))
    return dict(schema='trustrsi.reconciled-executions.v1', reconciler='library-budget-stop', source=str(source),
                manifest_sha256=digest(source / 'manifest.json'), model_calls=0,
                audits={'heldout': dict(task_ids=[task.task_id], source_split_checked=True, executions=entries)},
                pending_witnesses=[dict(file=str(p.relative_to(source)), sha256=digest(p)) for p in files]), tail
