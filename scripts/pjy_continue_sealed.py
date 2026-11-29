"""Continue missing development steps from original native execution receipts.

Completed executions are matched by audit, role and repetition, then regraded.
Before selection, supported ModularRSI recipes replay verified source and worker calls.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

from trustrsi.protocols.recovery import inspect_sealed_run
from trustrsi.provider import write_json


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--job-id',required=True)
    parser.add_argument('--execute',action='store_true')
    evidence=parser.add_mutually_exclusive_group()
    evidence.add_argument('--reconcile-claude',action='store_true',help='Verify partial single-task Claude Code native audit receipts')
    evidence.add_argument('--reconcile-tau',action='store_true',help='Verify an already completed native τ audit before retrying a rejected tool turn')
    evidence.add_argument('--reconciled-index',type=Path,help='Verified legacy task receipts for runs lacking a final execution manifest')
    evidence.add_argument('--livemath-judge',type=Path,help='Verified host-only judge retry directory for a partial LiveMathBench holdout')
    evidence.add_argument('--jobbench-rubric', type=Path,
                          help='Verified judge-recovery directory for a partial native JobBench holdout')
    evidence.add_argument('--reconcile-retail-judge',action='store_true',
                          help='Replay a Retail holdout with a witnessed single-criterion judge envelope error')
    evidence.add_argument('--appworld-turn-limit', type=int,
                          help='Reuse a witnessed AppWorld OPRO baseline and retry the interrupted candidate with this turn limit')
    evidence.add_argument('--appworld-audit-turn-limit', type=int,
                          help='Reuse a witnessed AppWorld initial holdout before executing its missing arms')
    evidence.add_argument('--reconcile-appworld', action='store_true',
                          help='Reuse a verified AppWorld holdout after a local relay connection failure')
    evidence.add_argument('--tau-first-episode', action='store_true',
                          help='Reconstruct the first τ² episode from its settled target, simulator and judge replies')
    evidence.add_argument('--bfcl-turn-limit', type=int,
                          help='Reuse a finished BFCL simulator episode and run the remaining source tasks')
    evidence.add_argument('--bfcl-balance-prefix', dest='balance_prefix', action='store_const',
                          const='bfcl_balance_prefix',
                          help='Replay settled BFCL tool turns before retrying a provider balance failure')
    evidence.add_argument('--spreadsheet-balance-prefix', dest='balance_prefix', action='store_const',
                          const='spreadsheet_balance_prefix',
                          help='Replay settled workbook reads before retrying a provider balance failure')
    evidence.add_argument('--appworld-codex-balance-prefix', dest='balance_prefix', action='store_const',
                          const='appworld_codex_balance_prefix',
                          help='Rebuild the completed AppWorld source and resume the original second invocation')
    evidence.add_argument('--banking-source-prefix', action='store_true',
                          help='Reuse completed Banking source episodes and their worker replies')
    evidence.add_argument('--deepsearch-source-prefix', action='store_true',
                          help='Reuse graded DeepSearchQA source episodes after a witnessed provider stop')
    evidence.add_argument('--widesearch-source-prefix', action='store_true',
                          help='Reuse graded WideSearch source episodes after a missing public retrieval result')
    evidence.add_argument('--terminal-source-prefix', action='store_true',
                          help='Regrade and reuse a sealed Terminal-Bench source submission')
    evidence.add_argument('--workbench-source-prefix', action='store_true',
                          help='Regrade and reuse a sealed WorkBench source task')
    evidence.add_argument('--travelplanner-editor', metavar='INVOCATION',
                          help='Reuse graded TravelPlanner source episodes and continue a rejected editor tool turn')
    evidence.add_argument('--codex-reconstruction',type=Path,
                          help='Verified offline restoration of the interrupted Codex source trajectory')
    evidence.add_argument('--normalize-sealed-worker-repeat', metavar='INVOCATION',
                          help='Remove a second identical JSON block from the last sealed ModularRSI analysis')
    evidence.add_argument('--normalize-sealed-worker-review', metavar='INVOCATION',
                          help='Remove a witnessed redundant assessment from the last sealed ModularRSI review')
    evidence.add_argument('--normalize-sealed-fenced-review', metavar='INVOCATION',
                          help='Preserve the sole fenced decision in the last sealed ModularRSI review')
    evidence.add_argument('--normalize-sealed-worker-digest', metavar='INVOCATION',
                          help='Restore the native wrapper around an archived RRSI digest with verified quotes')
    parser.add_argument('--interrupted-continuation',type=Path,
                        help='An intermediate native prefix run stopped by a settled editor tool-schema rejection')
    parser.add_argument('--withhold-full-file-write',action='store_true',
                        help='Continue a witnessed truncated TravelPlanner editor turn using short edits')
    parser.add_argument('--extension-editor',metavar='INVOCATION',
                        help='The later interrupted editor in a verified TravelPlanner continuation')
    parser.add_argument('--compact-new-edits',action='store_true',
                        help='Use short edits when a new TravelPlanner checkout contains large files')
    parser.add_argument('--normalize-duplicate-reply',action='store_true',
                        help='Resume a witnessed identical JSON repetition in a completed TravelPlanner worker reply')
    parser.add_argument('--unfinished-travelplanner-target',metavar='INVOCATION',
                        help='Resume the last target invocation that failed before native TravelPlanner grading')
    parser.add_argument('--first-tool-cpu-seconds', type=int, help='Continue a first source tool timeout with this per-process CPU bound on all target arms')
    parser.add_argument('--interrupted-source-invocation',
                        help='Resume a later interrupted source tool and retain complete preceding invocations')
    parser.add_argument('--codex-call-limit', type=int,
                        help='Reuse finished Codex source invocations and retry the one interrupted invocation with this request bound')
    args=parser.parse_args();source=args.source_run.resolve()
    if args.interrupted_source_invocation is not None and (
        args.first_tool_cpu_seconds is None
        or not re.fullmatch(r'source-[0-9]{6}', args.interrupted_source_invocation)
    ):
        parser.error('A native source invocation ID and a per-process tool CPU bound are required')
    if args.travelplanner_editor is not None and not re.fullmatch(r'worker-[0-9]{6}', args.travelplanner_editor):
        parser.error('TravelPlanner continuation requires a native worker invocation ID')
    if args.withhold_full_file_write and (args.travelplanner_editor is None or not args.interrupted_continuation):
        parser.error('A sealed TravelPlanner editor continuation is required to narrow the tool schema')
    if args.codex_reconstruction is not None and (
        args.codex_call_limit is not None or args.first_tool_cpu_seconds is not None or args.interrupted_continuation
    ):
        parser.error('Use one Codex source continuation')
    if args.extension_editor is not None and (
        not args.travelplanner_editor or not args.interrupted_continuation
        or not re.fullmatch(r'worker-[0-9]{6}', args.extension_editor)
    ):
        parser.error('A native editor invocation ID and the sealed TravelPlanner stages are required')
    if args.normalize_duplicate_reply and not args.extension_editor:
        parser.error('Specify the already sealed worker reply to verify')
    if args.unfinished_travelplanner_target is not None and (
        not args.travelplanner_editor or not args.interrupted_continuation
        or not re.fullmatch(r'source-[0-9]{6}', args.unfinished_travelplanner_target)
        or args.extension_editor or args.withhold_full_file_write or args.normalize_duplicate_reply
    ):
        parser.error('An unfinished target requires a sealed TravelPlanner continuation and target invocation ID')
    if args.compact_new_edits and not (args.withhold_full_file_write or args.normalize_duplicate_reply):
        parser.error('Compact new edits require evidence of a truncated full-file edit')
    environment_source = (args.appworld_turn_limit is not None or args.tau_first_episode
                          or args.bfcl_turn_limit is not None or args.banking_source_prefix
                          or args.deepsearch_source_prefix or args.widesearch_source_prefix or args.terminal_source_prefix
                          or args.workbench_source_prefix
                          or args.travelplanner_editor is not None)
    if environment_source and (
        args.codex_call_limit is not None or args.first_tool_cpu_seconds is not None
        or (args.interrupted_continuation and args.travelplanner_editor is None)
    ):
        parser.error('Use only one source continuation')
    if args.balance_prefix and (args.codex_call_limit is not None or args.first_tool_cpu_seconds is not None
                                or args.interrupted_continuation):
        parser.error('Use only one source continuation')
    worker_reply = next(((rule, invocation) for rule, invocation in (
        ('identical_json_repeat', args.normalize_sealed_worker_repeat),
        ('extra_review_assessment', args.normalize_sealed_worker_review),
        ('prefaced_fenced_review', args.normalize_sealed_fenced_review),
        ('rrsi_digest_suffix', args.normalize_sealed_worker_digest),
    ) if invocation is not None), None)
    if worker_reply and (
        not re.fullmatch(r'worker-[0-9]{6}', worker_reply[1])
        or args.codex_call_limit is not None or args.first_tool_cpu_seconds is not None or args.interrupted_continuation
    ):
        parser.error('Use the terminal worker invocation for one stateless source continuation')
    spec=json.loads((source/'manifest.json').read_text())
    def bind_manifest(directory):
        return {'directory':str(directory),'manifest_sha256':sha256((directory/'manifest.json').read_bytes()).hexdigest()}

    index_record=None
    appworld_audit = args.reconcile_appworld or args.appworld_audit_turn_limit is not None
    if args.reconcile_claude or args.reconcile_tau or appworld_audit:
        if args.reconcile_tau:
            from trustrsi.integrations.flashrsi.tau_receipts import reconcile_tau_audit
            index_record = reconcile_tau_audit(source)
        elif appworld_audit:
            from trustrsi.integrations.flashrsi.appworld_receipts import reconcile_appworld_audit
            index_record = reconcile_appworld_audit(source)
        else:
            from trustrsi.evidence.claude_receipts import reconcile_claude_audit
            index_record = reconcile_claude_audit(source)
        if args.first_tool_cpu_seconds is not None or args.interrupted_continuation or args.codex_call_limit is not None:
            parser.error('Audit reconciliation applies after native selection')
        args.root.mkdir(parents=True,exist_ok=False)
        args.reconciled_index=args.root/'reconciled-executions.json'
        write_json(args.reconciled_index,index_record)
    complete_audits=[]
    if args.first_tool_cpu_seconds is not None:
        if args.reconciled_index or args.interrupted_continuation or args.livemath_judge or args.codex_call_limit is not None or args.reconcile_retail_judge:
            parser.error('First tool recovery cannot be combined with other recovery options')
        spec['first_source_call'] = bind_manifest(source)
        if args.interrupted_source_invocation:
            spec['first_source_call']['invocation'] = args.interrupted_source_invocation
        spec['target'] = {**spec['target'], 'process_cpu_seconds':args.first_tool_cpu_seconds}
    elif args.balance_prefix:
        spec['first_source_call'] = {**bind_manifest(source), args.balance_prefix: True}
    elif (source/'trust/selection.json').exists():
        if (args.interrupted_continuation or args.codex_call_limit is not None or args.codex_reconstruction
                or environment_source or worker_reply):
            parser.error('Source continuation applies before native selection')
        spec.pop('invocation_prefix', None)
        spec['resume_from']={**bind_manifest(source),**{name+'_sha256':sha256(
            (source/'trust'/f'{name}.json').read_bytes()).hexdigest() for name in ('selection','events')}}
        if args.appworld_audit_turn_limit is not None:
            spec['target'] = {**spec['target'], 'max_turns': args.appworld_audit_turn_limit}
            spec['resume_from']['appworld_audit_turn_limit'] = args.appworld_audit_turn_limit
        if args.reconciled_index:
            index=args.reconciled_index.resolve()
            spec['resume_from']['reconciled_index']={'path':str(index),'sha256':sha256(index.read_bytes()).hexdigest()}
        if args.livemath_judge:
            judge=args.livemath_judge.resolve()
            spec['resume_from']['livemath_judge']={'directory':str(judge),
                'result_sha256':sha256((judge/'result.json').read_bytes()).hexdigest()}
        if args.jobbench_rubric:
            judge = args.jobbench_rubric.resolve()
            spec['resume_from']['jobbench_rubric'] = {'directory': str(judge),
                'result_sha256': sha256((judge/'judge-recovery.json').read_bytes()).hexdigest()}
        if args.reconcile_retail_judge:
            spec['resume_from']['reconcile_retail_judge'] = True
        complete_audits=inspect_sealed_run(spec['resume_from'],spec)['complete']
    else:
        if args.reconciled_index or args.livemath_judge or args.jobbench_rubric or args.reconcile_retail_judge:
            parser.error('Reconciled evidence applies to an existing selection')
        spec['invocation_prefix']=bind_manifest(source)
        if worker_reply:
            rule, invocation = worker_reply
            spec['invocation_prefix']['worker_reply_repair'] = {'invocation': invocation, 'rule': rule}
        if args.codex_reconstruction is not None:
            restored = args.codex_reconstruction.resolve()
            spec['invocation_prefix'].update(
                reconstruction=str(restored),
                reconstruction_sha256=sha256((restored/'result.json').read_bytes()).hexdigest(),
            )
        if args.tau_first_episode:
            spec['invocation_prefix']['tau_first_episode'] = True
        if args.banking_source_prefix:
            spec['invocation_prefix']['banking_source_prefix'] = True
        if args.deepsearch_source_prefix:
            spec['invocation_prefix']['deepsearch_source_prefix'] = True
        if args.widesearch_source_prefix:
            spec['invocation_prefix']['widesearch_source_prefix'] = True
        if args.terminal_source_prefix:
            spec['invocation_prefix']['terminal_source_prefix'] = True
        if args.workbench_source_prefix:
            spec['invocation_prefix']['workbench_source_prefix'] = True
        if args.travelplanner_editor is not None:
            spec['invocation_prefix'].update(
                travelplanner_source_prefix=True, editor_rejection=args.travelplanner_editor,
            )
        if args.bfcl_turn_limit is not None:
            spec['invocation_prefix']['bfcl_turn_limit'] = args.bfcl_turn_limit
            spec['target'] = {**spec['target'], 'max_turns': args.bfcl_turn_limit}
            spec['environments'] = [{**runtime, 'report_remaining_calls': True}
                                    for runtime in spec['environments']]
        if args.appworld_turn_limit is not None:
            spec['invocation_prefix']['appworld_turn_limit'] = args.appworld_turn_limit
            spec['target'] = {**spec['target'], 'max_turns': args.appworld_turn_limit}
        if args.codex_call_limit is not None:
            if args.interrupted_continuation:
                parser.error('Codex call-limit recovery cannot extend a MiniAgent worker continuation')
            spec['invocation_prefix']['call_limit_retry'] = args.codex_call_limit
        if args.interrupted_continuation:
            previous = args.interrupted_continuation.resolve()
            extension = bind_manifest(previous)
            if args.travelplanner_editor is not None:
                if args.unfinished_travelplanner_target is not None:
                    terminal = args.unfinished_travelplanner_target
                    result = previous / 'invocations' / terminal / 'result.json'
                    episode = previous / 'environment-travelplanner' / (terminal.removeprefix('source-')+'.json')
                    extension['incomplete_target'] = {
                        'invocation': terminal, 'result_sha256': sha256(result.read_bytes()).hexdigest(),
                        'episode_sha256': sha256(episode.read_bytes()).hexdigest(),
                    }
                else:
                    terminal = args.extension_editor or args.travelplanner_editor
                    invocation = previous / 'invocations' / terminal
                    extension.update(
                        terminal_editor=terminal,
                        editor_result_sha256=sha256((invocation/'result.json').read_bytes()).hexdigest(),
                    )
                    witness = invocation/'continued-turn.json'
                    if witness.is_file():
                        extension['continued_turn_sha256'] = sha256(witness.read_bytes()).hexdigest()
                current = json.loads((previous/'manifest.json').read_bytes())['invocation_prefix']
                if current.get('extension'):
                    extension['preceding'] = current['extension']
                if args.withhold_full_file_write:
                    extension['withhold_full_file_write'] = True
                if args.compact_new_edits:
                    extension['compact_new_edits'] = True
                if args.normalize_duplicate_reply:
                    extension['normalize_duplicate_reply'] = True
            spec['invocation_prefix']['extension'] = extension
    if index_record is None:
        args.root.mkdir(parents=True,exist_ok=False)
    config=args.root/'recipe.json';write_json(config,spec)
    job={'job_id':args.job_id,'algorithm':spec['algorithm']['name'],'harness':spec['harness'],
         'source_benchmark':spec['source']['name'],'audit_benchmarks':[a['benchmark']['name'] for a in spec['audits']],
         'config':str(config.resolve()),'image':spec['image'],'continued_from':str(source),
         'reused_complete_audits':complete_audits}
    write_json(args.root/'batch.json',{'scope':'development_only','formal':False,'jobs':[job]})
    command=[sys.executable,'-m','trustrsi','run','--config',str(config),'--output-dir',str(args.root),
             '--job-id',args.job_id,'--image',spec['image']]
    with (args.root/(args.job_id+'.preflight.log')).open('w') as log:
        checked=subprocess.run(command+['--check-only'],stdout=log,stderr=subprocess.STDOUT)
    receipt={'job_id':args.job_id,'preflight_exit':checked.returncode,'executed':False}
    if checked.returncode==0 and args.execute:
        with (args.root/(args.job_id+'.log')).open('w') as log:
            result=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT)
        receipt.update(executed=True,exit_code=result.returncode)
    write_json(args.root/(args.job_id+'.receipt.json'),receipt)
    print(json.dumps(receipt))

if __name__=='__main__':main()
