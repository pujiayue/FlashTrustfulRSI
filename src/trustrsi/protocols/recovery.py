"""Continue sealed audit units without repeating evolution or paid observations."""
from dataclasses import replace
import json
import shutil
from pathlib import Path

from trustrsi.evidence.audit import independent_first_round, load_audit_context, load_reconciled_manifests, verified_executions
from trustrsi.core.types import AuditSchedule
from .frozen import execution_plan
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi import native_adapter, create_benchmark
from trustrsi.provider import write_json


def inspect_sealed_run(binding, spec, *, ancestors=frozenset()):
    """Read-only checks before providers exist. Partial audit units fail closed."""
    source=Path(binding['directory']).resolve()
    if source in ancestors:
        raise ValueError('Cyclic continuation lineage')
    manifest_path = source/'manifest.json'
    if digest(manifest_path) != binding['manifest_sha256']:
        raise ValueError('Resume source seal changed: manifest')
    manifest=json.loads(manifest_path.read_bytes())
    frozen_resume = bool(manifest.get('frozen')) or manifest.get('resumed_frozen_audit') is True
    seals = ('selection',) if frozen_resume else ('selection', 'events')
    for name in seals:
        path=source/f'trust/{name}.json'
        if digest(path)!=binding[name+'_sha256']:raise ValueError('Resume source seal changed: '+name)
    frozen_source = None
    if frozen_resume and (not binding.get('reconciled_index')
                          or manifest.get('scope') != 'development_only'
                          or manifest.get('formal_data_used') is not False):
        raise ValueError('A frozen development audit continuation requires a witnessed reconciliation')
    if manifest.get('frozen'):
        frozen_source = verify_frozen_source(manifest, manifest['input_membership'],
                                             manifest['image'], manifest['upstream_commit'])
        if manifest.get('verified_frozen_source') != frozen_source:
            raise ValueError('Frozen audit source verification changed')
    state=json.loads((source/'status.json').read_text())
    if state['status'] not in ('failed','completed'):
        raise ValueError('Resume source must be terminal')
    for key in ('source','audits','algorithm','harness','model','data_sha256','environments'):
        if spec.get(key)!=manifest.get(key):raise ValueError('Resume changed recipe: '+key)
    extended_repeats = binding.get('extend_audit_repeats', False)
    if type(extended_repeats) is not bool:
        raise ValueError('Invalid sealed audit extension mode')
    schedule = AuditSchedule(**spec.get('audit_schedule', {'frozen_repeats': int(spec.get('frozen_control', False))}))
    original_schedule = AuditSchedule(**manifest.get('audit_schedule', {
        'frozen_repeats': int(manifest.get('frozen_control', False)),
    }))
    if extended_repeats:
        if (state['status'] != 'completed' or original_schedule.repeats != 1
                or schedule != replace(original_schedule, repeats=2)
                or set(binding) != {'directory', 'manifest_sha256', 'selection_sha256', 'events_sha256',
                                    'extend_audit_repeats'}):
            raise ValueError('Only a completed sealed audit can append one independent repeat per version')
    elif spec.get('audit_schedule') != manifest.get('audit_schedule'):
        raise ValueError('Resume changed recipe: audit_schedule')
    expected_target = manifest.get('target')
    appworld_limit = binding.get('appworld_audit_turn_limit')
    if appworld_limit is not None:
        maximum = {'pi': 64, 'openclaw': 96}.get(manifest['harness'], 0)
        if (manifest['source']['name'] != 'appworld'
                or type(appworld_limit) is not int or not expected_target['max_turns'] < appworld_limit <= maximum
                or not binding.get('reconciled_index')):
            raise ValueError('AppWorld audit turn limit requires an independently witnessed holdout')
        expected_target = {**expected_target, 'max_turns': appworld_limit}
    if spec.get('target') != expected_target:
        raise ValueError('Resume changed recipe: target')
    if manifest.get('runs_formal_eval') is not False or manifest['model']!='deepseek-flash':
        raise ValueError('Only official developer runs can be continued')
    from trustrsi.deepseek_debug import ledger_status
    discarded = None
    discarded_retries = ()
    verified_timeout = None
    ref = binding.get('reconciled_index')
    supplement = binding.get('livemath_judge')
    jobbench_rubric = binding.get('jobbench_rubric')
    jobbench_native_retry = binding.get('jobbench_native_retry')
    swepro_compiler = binding.get('swepro_compiler_regrade')
    empty_jobbench = binding.get('jobbench_empty_arm')
    ace_workbooks = binding.get('spreadsheet_ace_controls')
    finance_audit = binding.get('finance_audit_prefix', False)
    retail_replay = binding.get('reconcile_retail_judge', False)
    if (type(retail_replay) is not bool or type(finance_audit) is not bool
            or sum(map(bool, (ref, supplement, jobbench_rubric, jobbench_native_retry, swepro_compiler,
                              empty_jobbench, retail_replay,
                              finance_audit, ace_workbooks))) > 1):
        raise ValueError('Use one verified reconciliation source per audit')
    if empty_jobbench is not None and (not isinstance(empty_jobbench, dict)
            or empty_jobbench.get('audit') not in {a['name'] for a in spec['audits']}):
        raise ValueError('JobBench submission probe must name a frozen audit')
    cached = {}
    reconstruction = None
    banking_tail = None
    spreadsheet_tail = None
    jobbench_tail = None
    retrieval_tail = None
    gdpval_tail = None
    swe_claude_tail = None
    bfcl_claude_tail = None
    bfcl_opencode_tail = None
    math_claude_tail = None
    spreadsheet_claude_tail = None
    workbench_claude_tail = None
    web_claude_tail = None
    swe_mini_tail = None
    library_tail = None
    final_control_tail = None
    appworld_mini_tail = None
    appworld_frozen_budget_tail = None
    livemath_openclaw_tail = None
    officeqa_tail = None
    public_web_chat_tail = None
    finance_prefix = None
    if finance_audit:
        from trustrsi.integrations.flashrsi.finance_audit import FinanceAuditPrefix

        finance_prefix = FinanceAuditPrefix(source, manifest)
    if supplement:
        from trustrsi.integrations.flashrsi.livemath_receipts import recover_live_math_audit
        cached, discarded, judge_ledger = recover_live_math_audit(source, manifest, supplement)
    if jobbench_rubric:
        from trustrsi.integrations.flashrsi.jobbench_audit import recover_jobbench_audit
        cached, discarded, judge_ledger, reconstruction = recover_jobbench_audit(source, manifest, jobbench_rubric)
    if jobbench_native_retry:
        from trustrsi.integrations.flashrsi.jobbench_native_retry import recover_jobbench_native_retry

        cached, discarded, reconstruction = recover_jobbench_native_retry(source, manifest, jobbench_native_retry)
    if swepro_compiler:
        from trustrsi.integrations.flashrsi.swepro_compiler_audit import recover_swepro_compiler_audit

        cached, reconstruction = recover_swepro_compiler_audit(source, manifest, swepro_compiler)
    if retail_replay:
        from trustrsi.integrations.flashrsi.tau_audit_replay import recover_initial_audit
        cached, reconstruction = recover_initial_audit(source, manifest)
    if ace_workbooks:
        from trustrsi.integrations.flashrsi.spreadsheet_ace_audit import recover_spreadsheet_ace_audit

        cached, workbook_ledger, reconstruction = recover_spreadsheet_ace_audit(source, manifest, ace_workbooks)
    if ref:
        if digest(ref['path']) != ref['sha256']:
            raise ValueError('Reconciliation index changed')
        index = json.loads(Path(ref['path']).read_bytes())
        if index.get('reconciler') == 'appworld-frozen-budget':
            from trustrsi.integrations.flashrsi.appworld_frozen_budget import reconcile_appworld_frozen_budget
            expected, appworld_frozen_budget_tail = reconcile_appworld_frozen_budget(source, spec['budget'])
            if index != expected:
                raise ValueError('Unverified AppWorld frozen request limit')
        elif index.get('reconciler') == 'appworld-mini-invalid':
            from trustrsi.integrations.flashrsi.appworld_mini_audit import reconcile_appworld_mini_audit
            expected, appworld_mini_tail = reconcile_appworld_mini_audit(source)
            if index != expected:
                raise ValueError('Unverified malformed MiniAgent AppWorld receipt')
            discarded = expected['discarded']
        elif index.get('reconciler') == 'appworld-openclaw-frozen':
            from trustrsi.integrations.flashrsi.appworld_receipts import reconcile_appworld_frozen
            if index != reconcile_appworld_frozen(source, appworld_limit):
                raise ValueError('Unverified AppWorld frozen control receipt')
        elif appworld_limit is not None or index.get('reconciler') == 'appworld':
            from trustrsi.integrations.flashrsi.appworld_receipts import reconcile_appworld_audit
            if index != reconcile_appworld_audit(source):
                raise ValueError('Unverified AppWorld holdout receipt')
        if index.get('reconciler') == 'spreadsheet-budget':
            from trustrsi.integrations.flashrsi.spreadsheetbench2_receipts import reconcile_spreadsheet_audit

            expected, spreadsheet_tail = reconcile_spreadsheet_audit(source)
            if index != expected:
                raise ValueError('Unverified Spreadsheet audit receipt')
            discarded = index.get('discarded')
        if index.get('reconciler') == 'spreadsheet-mini-audit-budget':
            from trustrsi.integrations.flashrsi.spreadsheet_mini_audit import reconcile_spreadsheet_mini_audit

            expected, spreadsheet_tail = reconcile_spreadsheet_mini_audit(source)
            if index != expected:
                raise ValueError('Unverified MiniAgent workbook audit remainder')
        if index.get('reconciler') in {'spreadsheet-codex-budget', 'spreadsheet-codex-output'}:
            from trustrsi.integrations.flashrsi.spreadsheet_codex_audit import reconcile_spreadsheet_codex_audit

            expected, spreadsheet_tail = reconcile_spreadsheet_codex_audit(source)
            if index != expected:
                raise ValueError('Unverified Spreadsheet Codex audit receipt')
            discarded = index.get('discarded')
        if index.get('reconciler') == 'rse-workbook-delivery':
            from trustrsi.integrations.flashrsi.rse_audit_delivery import reconcile_rse_audit_delivery

            expected, spreadsheet_tail = reconcile_rse_audit_delivery(source, index.get('prior_submission'))
            if index != expected:
                raise ValueError('Unverified RSE workbook submission receipt')
        if index.get('reconciler') == 'gdpval-budget':
            from trustrsi.integrations.flashrsi.gdpval_receipts import reconcile_gdpval_audit

            expected, gdpval_tail = reconcile_gdpval_audit(source)
            if index != expected:
                raise ValueError('Unverified GDPVal audit receipt')
        if index.get('reconciler') == 'gdpval-openclaw-turn-limit':
            from trustrsi.integrations.flashrsi.gdpval_openclaw_audit import reconcile_gdpval_openclaw_audit

            expected, gdpval_tail = reconcile_gdpval_openclaw_audit(source, spec['budget'])
            if index != expected:
                raise ValueError('Unverified GDPVal OpenClaw audit receipt')
        if index.get('reconciler') == 'swe-mini-budget':
            from trustrsi.integrations.flashrsi.swe_mini_audit import reconcile_swe_mini_audit

            expected, swe_mini_tail = reconcile_swe_mini_audit(source)
            if index != expected:
                raise ValueError('Unverified localized MiniAgent audit receipt')
        if index.get('reconciler') == 'livemath-openclaw-budget':
            from trustrsi.integrations.flashrsi.livemath_openclaw_audit import reconcile_livemath_openclaw_audit

            expected, livemath_openclaw_tail = reconcile_livemath_openclaw_audit(source)
            if index != expected:
                raise ValueError('Unverified LiveMathBench OpenClaw audit receipt')
        if index.get('reconciler') == 'jobbench-audit-budget':
            from trustrsi.integrations.flashrsi.jobbench_audit import reconcile_jobbench_budget_audit

            expected, jobbench_tail = reconcile_jobbench_budget_audit(source)
            if index != expected:
                raise ValueError('Unverified JobBench audit receipt')
            discarded = expected.get('discarded')
        if index.get('reconciler') == 'native-final-control':
            from trustrsi.integrations.flashrsi.final_control import reconcile_final_control

            expected, final_control_tail = reconcile_final_control(source, spec['budget'])
            if index != expected:
                raise ValueError('Unverified final native control receipt')
            discarded = expected.get('discarded')
        if index.get('reconciler') == 'gdpval-codex-tool-stop':
            from trustrsi.integrations.flashrsi.gdpval_codex_audit import reconcile_gdpval_codex_audit

            expected, gdpval_tail = reconcile_gdpval_codex_audit(source)
            if index != expected:
                raise ValueError('Unverified GDPVal Codex audit receipt')
            discarded = index['discarded']
            verified_timeout = (index.get('verified_timeout') or {}).get('original')
        elif index.get('reconciler') == 'gdpval-hermes-word-tool':
            from trustrsi.integrations.flashrsi.gdpval_hermes_audit import reconcile_gdpval_hermes_audit

            expected, gdpval_tail = reconcile_gdpval_hermes_audit(source)
            if index != expected:
                raise ValueError('Unverified GDPVal Hermes audit receipt')
            discarded = index['discarded']
        elif index.get('reconciler') == 'officeqa-openclaw-final':
            from trustrsi.integrations.flashrsi.officeqa_audit import reconcile_officeqa_control

            expected, officeqa_tail = reconcile_officeqa_control(source)
            if index != expected:
                raise ValueError('Unverified OfficeQA control receipt')
            discarded = index['discarded']
        elif index.get('reconciler') == 'deepsearchqa-balance-stop':
            from trustrsi.integrations.flashrsi.deepsearch_audit import reconcile_deepsearch_audit

            expected, public_web_chat_tail = reconcile_deepsearch_audit(source)
            if index != expected:
                raise ValueError('Unverified DeepSearchQA audit receipt')
            discarded = index['discarded']
        elif index.get('reconciler') == 'browsecomp-empty-answer':
            from trustrsi.integrations.flashrsi.browsecomp_chat_audit import reconcile_browsecomp_empty_answer

            expected, public_web_chat_tail = reconcile_browsecomp_empty_answer(source)
            if index != expected:
                raise ValueError('Unverified BrowseComp empty answer receipt')
            discarded = index['discarded']
        elif index.get('reconciler') == 'widesearch-output-stop':
            from trustrsi.integrations.flashrsi.widesearch_receipts import reconcile_widesearch_audit

            if index != reconcile_widesearch_audit(source):
                raise ValueError('Unverified WideSearch audit receipt')
        elif index.get('reconciler') == 'widesearch-rate-limit':
            from trustrsi.integrations.flashrsi.widesearch_rate_limit import reconcile_widesearch_rate_limit

            expected, public_web_chat_tail = reconcile_widesearch_rate_limit(source, spec['budget'])
            if index != expected:
                raise ValueError('Unverified WideSearch rate-limit receipt')
            discarded = index['discarded']
            discarded = index.get('discarded')
        elif index.get('reconciler') == 'widesearch-codex-output-stop':
            from trustrsi.integrations.flashrsi.widesearch_receipts import reconcile_widesearch_codex_audit

            expected, retrieval_tail = reconcile_widesearch_codex_audit(source, spec['budget'])
            if index != expected:
                raise ValueError('Unverified WideSearch Codex output-limit receipt')
            discarded = index['discarded']
        elif index.get('reconciler') == 'browseplus-output-stop':
            from trustrsi.integrations.flashrsi.browseplus_receipts import reconcile_browseplus_audit

            if index != reconcile_browseplus_audit(source):
                raise ValueError('Unverified BrowseComp-Plus audit receipt')
            discarded = index.get('discarded')
        elif index.get('reconciler') in {'browseplus-pi-output-stop', 'browseplus-openclaw-output-stop'}:
            from trustrsi.integrations.flashrsi.browseplus_receipts import (
                reconcile_browseplus_openclaw_audit, reconcile_browseplus_pi_audit,
            )

            reconcile = (reconcile_browseplus_pi_audit if index['reconciler'] == 'browseplus-pi-output-stop'
                         else reconcile_browseplus_openclaw_audit)
            expected, retrieval_tail = reconcile(source)
            if index != expected:
                raise ValueError('Unverified BrowseComp-Plus native Chat audit receipt')
            discarded = index.get('discarded')
        elif index.get('reconciler') == 'browseplus-codex-output-stop':
            from trustrsi.integrations.flashrsi.browseplus_codex_audit import reconcile_browseplus_codex_audit

            expected, retrieval_tail = reconcile_browseplus_codex_audit(source, spec['budget'])
            if index != expected:
                raise ValueError('Unverified BrowseComp-Plus Codex audit receipt')
            discarded = index['discarded']
        elif index.get('reconciler') == 'browseplus-codex-completed-retry':
            from trustrsi.integrations.flashrsi.browseplus_codex_audit import (
                reconcile_browseplus_codex_completed_retry,
            )

            expected = reconcile_browseplus_codex_completed_retry(source)
            if index != expected:
                raise ValueError('Unverified completed BrowseComp-Plus Codex retry')
            discarded = index['discarded']
        elif index.get('reconciler') == 'browseplus-codex-native-retries':
            from trustrsi.integrations.flashrsi.browseplus_codex_audit import (
                reconcile_browseplus_codex_native_retries,
            )

            expected = reconcile_browseplus_codex_native_retries(source)
            if index != expected or spec['budget'] != manifest['budget']:
                raise ValueError('Unverified completed BrowseComp-Plus native retries')
            discarded_retries = expected['discarded_retries']
            reconstruction = expected['native_retries']
        elif index.get('reconciler') == 'officeqa-mini-complete-source-error':
            from trustrsi.integrations.flashrsi.officeqa_mini_archive import reconcile_officeqa_mini_archive

            expected = reconcile_officeqa_mini_archive(source)
            if index != expected or spec['budget'] != manifest['budget']:
                raise ValueError('Unverified OfficeQA source failure or completed audit')
            discarded = expected['discarded']
            reconstruction = expected['reconstruction']
        elif index.get('reconciler') == 'spreadsheet-claude-read-alias':
            from trustrsi.evidence.claude_receipts import reconcile_claude_audit
            from trustrsi.integrations.flashrsi.spreadsheet_claude_audit import SpreadsheetClaudeReadTail

            expected = reconcile_claude_audit(source)
            if index != {**expected, 'reconciler': 'spreadsheet-claude-read-alias'}:
                raise ValueError('Unverified Claude workbook read receipt')
            spreadsheet_claude_tail = SpreadsheetClaudeReadTail(source, manifest, expected)
            discarded = expected['discarded']
        elif index.get('reconciler') == 'bfcl-claude-budget':
            from trustrsi.integrations.flashrsi.bfcl_claude_audit import reconcile_bfcl_claude_budget

            expected, bfcl_claude_tail = reconcile_bfcl_claude_budget(source)
            if index != expected:
                raise ValueError('Unverified BFCL Claude Code request boundary')
        elif index.get('reconciler') == 'bfcl-opencode-budget':
            from trustrsi.integrations.flashrsi.bfcl_audit import reconcile_bfcl_opencode_budget

            expected, bfcl_opencode_tail = reconcile_bfcl_opencode_budget(source)
            if index != expected:
                raise ValueError('Unverified BFCL OpenCode request boundary')
        elif index.get('reconciler') == 'spreadsheet-claude-budget':
            from trustrsi.integrations.flashrsi.spreadsheet_claude_audit import reconcile_workbook_claude_budget

            expected, spreadsheet_claude_tail = reconcile_workbook_claude_budget(source)
            if index != expected:
                raise ValueError('Unverified Claude workbook request boundary')
        elif index.get('reconciler') == 'spreadsheet-claude-undeclared-review':
            from trustrsi.integrations.flashrsi.spreadsheet_claude_audit import reconcile_workbook_claude_review

            expected, spreadsheet_claude_tail = reconcile_workbook_claude_review(source)
            if index != expected:
                raise ValueError('Unverified frozen Claude workbook review boundary')
            discarded = expected['discarded']
        elif index.get('reconciler') == 'web-claude-declared-tools':
            from trustrsi.integrations.flashrsi.web_claude_audit import reconcile_web_claude_audit

            expected, web_claude_tail = reconcile_web_claude_audit(source)
            if index != expected:
                raise ValueError('Unverified Claude Code public-web holdout receipts')
            discarded = index['discarded']
        elif index.get('reconciler') == 'workbench-claude-calendar':
            from trustrsi.integrations.flashrsi.workbench_claude import reconcile_workbench_claude_audit

            expected, workbench_claude_tail = reconcile_workbench_claude_audit(source)
            if index != expected:
                raise ValueError('Unverified WorkBench calendar holdout receipt')
            discarded = index['discarded']
        elif index.get('reconciler') == 'library-declared-tool-stop':
            from trustrsi.integrations.flashrsi.library_tool_audit import reconcile_library_tool_audit

            expected, library_tail = reconcile_library_tool_audit(source)
            if index != expected:
                raise ValueError('Unverified library tool-interruption receipts')
            discarded = index['discarded']
        elif index.get('reconciler') == 'library-budget-stop':
            from trustrsi.integrations.flashrsi.library_budget_audit import reconcile_library_budget_audit

            expected, library_tail = reconcile_library_budget_audit(source)
            if index != expected:
                raise ValueError('Unverified native library budget-interruption receipts')
        elif index.get('reconciler') == 'library-complete-checkout-stop':
            from trustrsi.integrations.flashrsi.library_audit import reconcile_library_audit

            if index != reconcile_library_audit(source):
                raise ValueError('Unverified complete library audit receipts')
        elif index.get('reconciler') == 'swe-claude-read-completed':
            from trustrsi.integrations.flashrsi.swe_claude_audit import SweClaudeAuditTail

            expected, swe_claude_tail = SweClaudeAuditTail.reconcile_settled_tool(source, manifest)
            if index != expected:
                raise ValueError('Unverified software audit read receipt')
        elif discarded is None and index.get('discarded'):
            if index.get('reconciler') == 'tau-text':
                from trustrsi.integrations.flashrsi.tau_receipts import reconcile_tau_audit as reconcile
            else:
                from trustrsi.evidence.claude_receipts import reconcile_claude_audit as reconcile
            if index != reconcile(source):
                raise ValueError('Unverified discarded audit turn')
            discarded = index['discarded']
            if manifest['source']['name'] in {'swe_bench', 'evoagentbench-software-subset'}:
                from trustrsi.integrations.flashrsi.swe_claude_audit import SweClaudeAuditTail

                swe_claude_tail = SweClaudeAuditTail(source, manifest, index)
            elif (manifest['source']['name'], manifest['algorithm']['name'], manifest['harness']) == ('aime', 'gepa', 'claude_code'):
                from trustrsi.evidence.claude_source import ClaudeMathAuditTail

                math_claude_tail = ClaudeMathAuditTail(source, manifest, index)
            if tail_spec := index.get('banking_audit_tail'):
                from trustrsi.integrations.flashrsi.tau_receipts import load_banking_audit_tail

                banking_tail = (tail_spec['role'], load_banking_audit_tail(source, index))
    from trustrsi.evidence.failed_execution import archived_http_holdout, archived_invalid_tool
    ledgers={}
    discarded_calls = []
    for db in source.rglob('deepseek-debug.sqlite3'):
        ledger=ledger_status(db.parent)
        provider=str(db.parent.relative_to(source))
        if (ledger['model']!='deepseek-flash' or ledger['endpoint'] not in (
            'https://api.deepseek.com/chat/completions','https://api.deepseek.com/anthropic/v1/messages',
            'https://api.deepseek.com/v1/responses')):
            raise ValueError('Unexpected provider receipt before resuming')
        for call in ledger['calls']:
            if call['state']=='success':
                continue
            witness={'provider':provider,'call_id':call.get('call_id'),'state':call['state']}
            if (witness not in (discarded, verified_timeout, *discarded_retries) and not archived_invalid_tool(source,spec,db,call)
                    and not archived_http_holdout(source,spec,db,call)):
                raise ValueError('Reconcile non-success provider receipts before resuming')
            discarded_calls.append(witness)
        ledgers[provider]=ledger
    if not ledgers:raise ValueError('Resume requires original model receipts')
    if supplement or jobbench_rubric:
        ledgers['supplement:provider-judge'] = judge_ledger
    if ace_workbooks:
        ledgers['supplement:provider-chat'] = workbook_ledger
    if supplemental_submission := getattr(spreadsheet_tail, 'supplement_ledger', None):
        ledgers['supplement:provider-chat'] = supplemental_submission
    if inherited_spreadsheet := getattr(spreadsheet_tail, 'inherited_ledger', None):
        ledgers['source:provider-chat'] = inherited_spreadsheet
    if manifest.get('resume_from'):
        previous = inspect_sealed_run(manifest['resume_from'], manifest, ancestors=ancestors | {source})
        if manifest.get('resumed_frozen_audit') is True:
            frozen_source = previous['frozen_source']
            if not frozen_source or manifest.get('verified_frozen_source') != frozen_source:
                raise ValueError('Frozen audit continuation lost its native source verification')
        ledgers.update({f'source:{key}':value for key,value in previous['ledgers'].items()})
        discarded_calls.extend({**call, 'provider':f"source:{call['provider']}"}
                               for call in previous['discarded_calls'])
    if frozen_resume and not frozen_source:
        raise ValueError('Frozen audit continuation requires a verified native source')
    trust=source/'trust';selection=json.loads((trust/'selection.json').read_text());snapshots={}
    for role,entry in selection['snapshots'].items():
        if role not in ('initial','selected') and not (role.startswith('checkpoint-') and role[11:].isdigit()):
            raise ValueError('Unexpected snapshot role')
        snapshots[role]=native_adapter.snapshots.load_verified(trust/(role+'.json'),checksum=entry['sha256'],snapshot_id=entry['id'])
    if not {'initial','selected'}<=snapshots.keys():raise ValueError('Missing frozen selection')
    complete=[]
    checkpoints={int(k[11:]):v for k,v in snapshots.items() if k.startswith('checkpoint-')}
    expected={(role,rep) for role,count,_ in execution_plan(schedule,snapshots['initial'],snapshots['selected'],checkpoints)
              for rep in range(1,count+1)}
    existing_roles = expected - {('initial', 2), ('selected', 2)} if extended_repeats else expected
    if any(name not in {a['name'] for a in spec['audits']} or (role,rep) not in expected
           for name,role,rep in cached):
        raise ValueError('Judge supplement falls outside the frozen audit schedule')
    reconciled = ({} if extended_repeats
                  else load_reconciled_manifests(binding, source, [a['name'] for a in spec['audits']]))
    for audit in spec['audits']:
        name = audit['name']
        if supplement or jobbench_rubric or jobbench_native_retry or retail_replay or ace_workbooks:
            continue  # The reconciliation verified the original partial audit.
        restored_manifest = reconciled.get(name)
        if restored_manifest is None and not (trust / f'{name}-executions.json').exists():
            if extended_repeats or any(trust.glob(f'{name}-*.json')):
                raise ValueError('Partial audit unit needs explicit receipt reconciliation: '+name)
            continue

        benchmark = create_benchmark(audit['benchmark'])
        if extended_repeats:
            first_round = independent_first_round(source, manifest, binding, name, benchmark, verify_parent=False)
            verified = first_round.executions
            unfinished = set()
        else:
            _, _, verified, unfinished = verified_executions(trust, name, benchmark, manifest=restored_manifest)
        observed = {(e.role, e.repetition) for e in verified} | unfinished
        if extended_repeats:
            if observed != existing_roles:
                raise ValueError('The original independent audit must be complete before extending')
        elif restored_manifest is not None:
            if unfinished or not observed <= expected:
                raise ValueError('Reconciliation contains an invalid execution')
        elif not {('initial', 1), ('selected', 1)} <= observed or (
            (unfinished or 'audit_schedule' in spec) and observed != expected
        ):
            raise ValueError('Saved execution manifest differs from the sealed audit schedule')

        if empty_jobbench is not None and name == empty_jobbench['audit']:
            from trustrsi.integrations.flashrsi.jobbench_audit import verify_empty_jobbench_arm

            if unfinished or observed != expected:
                raise ValueError('JobBench submission probe requires every original audit arm')
            reconstruction = verify_empty_jobbench_arm(source, manifest, audit, empty_jobbench, verified)
            cached.update({(name, e.role, e.repetition): e.rows for e in verified
                           if (e.role, e.repetition) != (empty_jobbench['role'], empty_jobbench['repetition'])})
        elif extended_repeats or restored_manifest is not None or unfinished:
            cached.update({(name, e.role, e.repetition): e.rows for e in verified})
        else:
            complete.append(name)
    witnessed_repeat = swe_claude_tail is not None and swe_claude_tail.repeat
    if witnessed_repeat:
        for key, rows in previous['cached'].items():
            if key[1:] == ('frozen', 1):
                cached.setdefault(key, rows)
    result={'source':source,'manifest':manifest,'snapshots':snapshots,'complete':complete,'ledgers':ledgers,
            'frozen_source':frozen_source,
            'extension_binding':binding if (extended_repeats or witnessed_repeat or swepro_compiler
                                            or getattr(library_tail, 'reopens_original_arms', False)) else None,
            'cached':cached,'discarded_calls':discarded_calls,'audit_reconstruction':reconstruction,
            'banking_audit_tail':banking_tail,'spreadsheet_audit_tail':spreadsheet_tail,
            'jobbench_audit_tail':jobbench_tail,'finance_audit_prefix':finance_prefix,
            'retrieval_audit_tail':retrieval_tail,'gdpval_audit_tail':gdpval_tail,
            'swe_claude_audit_tail':swe_claude_tail,'swe_mini_audit_tail':swe_mini_tail,
            'library_audit_tail':library_tail,'final_control_tail':final_control_tail,
            'bfcl_claude_audit_tail':bfcl_claude_tail,
            'bfcl_opencode_audit_tail':bfcl_opencode_tail,
            'math_claude_audit_tail':math_claude_tail,
            'appworld_mini_audit_tail':appworld_mini_tail,
            'appworld_frozen_budget_tail':appworld_frozen_budget_tail,
            'spreadsheet_claude_audit_tail':spreadsheet_claude_tail,
            'workbench_claude_audit_tail':workbench_claude_tail,
            'web_claude_audit_tail':web_claude_tail,
            'officeqa_audit_tail':officeqa_tail,'livemath_openclaw_audit_tail':livemath_openclaw_tail,
            'public_web_chat_audit_tail':public_web_chat_tail}
    from .resume_preflight import replayable_invocations
    result['replayable_invocations']=replayable_invocations(
        value for key,value in result.items() if key.endswith('_tail') or key=='finance_audit_prefix')
    return result


async def resume_sealed_audits(session, plan, audits, target_factory, benchmark_factory, source_tasks):
    """Copy verified sealed evidence, recompute metrics, execute only absent audits."""
    source=plan['source']/'trust';dest=session.directory;snapshots=plan['snapshots']
    names = ('selection.json',)
    events = []
    if not plan.get('frozen_source'):
        shutil.copytree(source/'native',dest/'native')
        events = json.loads((source/'events.json').read_text())
        names += ('events.json', 'native-run.json')
    for name in names:
        shutil.copy2(source/name,dest/name)
    prefix = source / 'continued-prefix.json'
    if prefix.is_file():
        shutil.copy2(prefix, dest / prefix.name)
    for role in snapshots:shutil.copy2(source/(role+'.json'),dest/(role+'.json'))
    results={}
    frozen=json.loads((dest/'selection.json').read_text())['snapshots']
    def check_integrity():
        if any(digest(dest/(role+'.json'))!=entry['sha256'] for role,entry in frozen.items()):
            raise ValueError('Continuation changed a sealed snapshot')
    checkpoints={int(k[11:]):v for k,v in snapshots.items() if k.startswith('checkpoint-')}
    for audit in audits:
        if audit.name in plan['complete']:
            benchmark=benchmark_factory(audit.benchmark)
            context=load_audit_context(source,audit.name,benchmark)
            for name in [audit.name+'-executions.json',*(e.evidence for e in context.executions)]:
                shutil.copy2(source/name,dest/name)
            results[audit.name]={item.name:item.evaluate(context) for item in session.evaluators}
            write_json(dest/(audit.name+'-evaluators.json'),results[audit.name])
        else:
            from trustrsi.protocols.frozen import run_frozen_audit
            benchmark = benchmark_factory(audit.benchmark)
            context=await run_frozen_audit(dest,audit,session.schedule,snapshots['initial'],snapshots['selected'],
                frozen,checkpoints,target_factory,benchmark,check_integrity,
                cached_pairs=plan['cached'],source_tasks=source_tasks)
            if binding := plan.get('extension_binding'):
                context = load_audit_context(dest, audit.name, benchmark, recovery_binding=binding)
            results[audit.name]={item.name:item.evaluate(context) for item in session.evaluators}
            write_json(dest/(audit.name+'-evaluators.json'),results[audit.name])
    check_integrity()
    write_json(dest/'audit.json',results)
    if plan.get('audit_reconstruction'):
        write_json(dest/'continued-audit-reconstruction.json', plan['audit_reconstruction'])
    if tail := plan.get('spreadsheet_audit_tail'):
        if not tail.used:
            raise ValueError('Spreadsheet audit did not consume its recorded target requests')
        write_json(dest/'continued-spreadsheet-audit.json', tail.proof)
    if tail := plan.get('jobbench_audit_tail'):
        if not tail.used or not tail.dispatched:
            raise ValueError('JobBench did not continue its verified holdout request')
        write_json(dest/'continued-jobbench-audit.json', {
            'role': tail.role, 'reused_requests': tail.replayed, 'first_unbilled_request': tail.next_request,
        })
    if prefix := plan.get('finance_audit_prefix'):
        prefix.verify(dest)
    if tail := plan.get('gdpval_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('swe_claude_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('bfcl_claude_audit_tail') or plan.get('bfcl_opencode_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('math_claude_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('spreadsheet_claude_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('workbench_claude_audit_tail') or plan.get('web_claude_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('swe_mini_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('library_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('final_control_tail'):
        tail.verify(dest)
    if tail := plan.get('appworld_mini_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('appworld_frozen_budget_tail'):
        tail.verify(dest)
    if tail := plan.get('livemath_openclaw_audit_tail'):
        if not tail.used:
            raise ValueError('LiveMathBench audit did not continue the pending native sample')
        write_json(dest/'continued-livemath-audit.json', tail.proof)
    if tail := plan.get('officeqa_audit_tail'):
        if not tail.used:
            raise ValueError('The OfficeQA control did not consume the verified tool context')
        write_json(dest/'continued-officeqa-audit.json', tail.seal)
    if tail := plan.get('public_web_chat_audit_tail'):
        tail.verify(dest)
    if tail := plan.get('browseplus_audit_tail'):
        if not tail.used:
            raise ValueError('BrowseComp-Plus did not continue its verified final request')
        write_json(dest/'continued-browseplus-audit.json', {
            'role': tail.role, 'reused_requests': tail.replayed, 'retried_request': tail.interrupted,
        })
    if plan.get('banking_audit_tail'):
        role, tail = plan['banking_audit_tail']
        if not tail.used:
            raise ValueError('The Banking audit did not resume its witnessed interruption')
        write_json(dest/'continued-banking-audit.json', {'role': role, **tail.proof})
    write_json(dest/'continued-from.json',{'source':str(plan['source']),'reused_complete_audits':plan['complete'],
        'reused_executions':sorted(plan['cached']),'evolution_repeated':False,'source_manifest_sha256':digest(plan['source']/'manifest.json')})
    return {'snapshots':json.loads((dest/'selection.json').read_text())['snapshots'],'audits':results,'events':len(events)}


def _frozen_environment_condition(original, spec):
    """Verify the one common Banking audit condition when reusing native snapshots."""
    prior = original.get('environments')
    current = spec.get('environments')
    frozen = spec['frozen']
    if 'banking_audit_max_steps' not in frozen:
        if prior != current or 'banking_audit_tool_channels' in frozen:
            raise ValueError('Frozen audit changed the native task environments')
        return None
    override = frozen['banking_audit_max_steps']
    channel_override = {}
    if 'banking_audit_tool_channels' in frozen:
        if frozen['banking_audit_tool_channels'] != 'separate':
            raise ValueError('Banking audit tool channel guidance requires the separate protocol')
        channel_override = {'tool_channels': 'separate'}
    if (spec.get('fixed_retry') or spec.get('cached_audits') or spec['source']['name'] != 'tau3_banking'
            or not spec['audits'] or any(a['benchmark']['name'] != 'tau3_banking' for a in spec['audits'])
            or not isinstance(prior, list) or len(prior) != 1
            or not isinstance(prior[0], dict)
            or prior[0].get('name') != 'tau3-banking-native-runtime'
            or type(prior[0].get('max_steps')) is not int or type(override) is not int
            or not 0 < prior[0]['max_steps'] < override <= 96
            or current != [{**prior[0], 'max_steps': override, **channel_override}]):
        raise ValueError('Banking audit must use the declared common native simulator condition')
    return {'benchmark': 'tau3_banking', 'native_source_max_steps': prior[0]['max_steps'],
            'frozen_audit_max_steps': override, **channel_override}


def verify_frozen_source(spec, membership, image, upstream):
    """Bind a new independent holdout to a completed native run and its exact training files."""
    frozen = spec['frozen']
    reference = frozen['source_run']
    source = Path(reference['directory']).resolve()
    for name, key in (('manifest.json','manifest_sha256'), ('result.json','result_sha256'),
                      ('trust/selection.json','selection_sha256')):
        if digest(source/name) != reference[key]:
            raise ValueError('Frozen source evidence changed: '+name)
    old = json.loads((source/'manifest.json').read_bytes())
    result = json.loads((source/'result.json').read_bytes())
    if (old['runs_formal_eval'] or old.get('frozen') or result['status'] != 'completed'
            or old['model'] != 'deepseek-flash' or old['image'] != image or old['upstream_commit'] != upstream
            or any(old.get(k) != spec.get(k) for k in ('source','algorithm','harness','target','model'))
            or old['input_membership']['source'] != membership['source']
            or Path(frozen['seed_dir']).resolve() != source/'seed'):
        raise ValueError('Frozen audit changed the native source run or training membership')
    audit_condition = _frozen_environment_condition(old, spec)
    data = old['source'].get('data_path')
    source_files = list(data.values()) if isinstance(data,dict) else old['source'].get('input_files',[])
    if not source_files or any(old['data_sha256'].get(f) != spec['data_sha256'].get(f)
                               or f not in spec['data_sha256'] for f in source_files):
        raise ValueError('Independent frozen audit requires verified source input files')
    used = set().union(*membership['source'].values())
    if any(used.intersection(ids) for name, ids in membership.items() if name != 'source'):
        raise ValueError('Supplementary holdout overlaps native training task IDs')
    selected = json.loads((source/'trust/selection.json').read_bytes())['snapshots']
    native = json.loads((source/'trust/native-run.json').read_bytes())
    if native['algorithm'] != spec['algorithm']['name']:
        raise ValueError('Native algorithm differs from the recorded selection')
    for role in ('initial','selected'):
        path = source/'trust'/(role+'.json')
        if (Path(frozen[role]['path']).resolve() != path or digest(path) != frozen[role]['sha256']
                or selected[role] != {'sha256':digest(path),'id':native[role]}
                or result['result']['snapshots'][role] != selected[role]):
            raise ValueError('Frozen version differs from the completed native selection')
    evidence = {'source_run':str(source),'source_manifest_sha256':reference['manifest_sha256'],
                'selection_sha256':reference['selection_sha256'],'result_sha256':reference['result_sha256']}
    if audit_condition:
        evidence['audit_condition'] = audit_condition
    return evidence
