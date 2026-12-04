"""Build bounded development runs from native collaborators."""

import hashlib
import json
from pathlib import Path
import re
import tempfile

from trustrsi.protocols.holdout import validate_holdout
from trustrsi.core.applicability import IncompatibleConfiguration, source_score_incompatibility, validate_session
from trustrsi.core.registry import audit_plugins
from trustrsi.core.types import AuditSchedule, AuditSpec
from trustrsi.evidence.provenance import digest
from trustrsi.experiments.configs.compose import load_spec
from trustrsi.experiments.outcomes import audit_outcome, ExecutionFailure
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter, native_inventory
from trustrsi.protocols.session import TrustSession
from trustrsi.integrations.flashrsi.runtime import SNAPSHOT_HARNESSES, CONTEXT_HARNESSES, target_config, execution_role_slug
from trustrsi.integrations.flashrsi.runtime.container import bind_snapshot_harness
from trustrsi.provider import write_json


def _composition_digest():
    package = Path(__file__).resolve().parents[2]
    sources = (Path(__file__), package / 'experiments/commands.py', package / 'experiments/configs/compose.py',
               package / 'experiments/runners/fixed_retry.py',
               package / 'protocols/session.py', package / 'protocols/recovery.py',
               package / 'protocols/resume_preflight.py', package / 'metrics/component.py',
               package / 'core/applicability.py', package / 'experiments/outcomes.py',
               package / 'legacy/native_container.py', package / 'legacy/native_entry.py',
               package / 'legacy/composition_recovery.py',
               package / 'integrations/flashrsi/workers.py', package / 'legacy/claude_container.py',
               package / 'integrations/flashrsi/source_recovery.py',
               package / 'integrations/flashrsi/tau_retail_analysis.py',
               package / 'integrations/flashrsi/library_checkout.py',
               package / 'integrations/flashrsi/library_audit.py',
               package / 'integrations/flashrsi/library_budget_audit.py',
               package / 'integrations/flashrsi/library_tool_audit.py',
               package / 'integrations/flashrsi/swe_bench_pro.py',
               package / 'integrations/flashrsi/swepro_compiler_audit.py',
               package / 'integrations/flashrsi/web_editor.py',
               package / 'integrations/flashrsi/web_review.py',
               package / 'integrations/flashrsi/web_worker_reply.py',
               package / 'integrations/flashrsi/web_analysis.py',
               package / 'integrations/flashrsi/web_claude_audit.py',
               package / 'integrations/flashrsi/web_claude_source.py',
               package / 'integrations/flashrsi/web_source_archive.py',
               package / 'legacy/claude_entry.py', package / 'legacy/deepseek_anthropic.py',
               *sorted((package / 'metrics/t1').glob('*.py')),
               *sorted((package / 'evidence').glob('*.py')),
               *sorted((package / 'integrations/flashrsi/runtime').glob('*.py')))
    return hashlib.sha256(''.join(digest(path) for path in sources).encode('ascii')).hexdigest()


def native_preflight(spec,benchmark,budget,worker_spec):
    """Construct native collaborators in a disposable seed before any provider exists."""
    harnesses = native_adapter.harnesses
    if spec['harness'] not in CONTEXT_HARNESSES:
        return {'status':'inherited_adapter_requires_prepared_runtime','harness':spec['harness'],'model_requests':0}
    llm={'model_name':'deepseek-flash','api_key':'no-secret','base_url':'http://model-gateway/v1',
         'max_tokens':budget.per_call_output}
    with tempfile.TemporaryDirectory(prefix='ftrsi-compose-preflight-') as temp:
        seed=harnesses.create_seed(spec['harness'],Path(temp)/'seed')
        if spec.get('controlled_instruction') and not spec.get('frozen') and not spec.get('resume_from'):
            harnesses.append_instruction(spec['harness'], seed, spec['controlled_instruction'])
        target=native_adapter.create_agent(spec['harness'], target_config(spec['harness'], seed, llm, spec.get('target')))
        async def preflight_only(*args):raise RuntimeError('Preflight never executes tasks')
        harnesses.bind_environment(target, preflight_only)
        if worker_spec['type']=='none':
            return {'status':'native_frozen_evaluation_only','worker_instantiated':False,'model_requests':0}
        if worker_spec['type']=='llm':worker=harnesses.text_worker({'name':'llm','type':'llm','llm':llm})
        else:
            seed=harnesses.create_seed('miniagent',Path(temp)/'worker-seed')
            worker=native_adapter.create_agent('miniagent', {'name':'miniagent','type':'agent','source_dir':str(seed),'llm':llm})
        algorithm=native_adapter.create_algorithm(spec['algorithm']['name'], spec['algorithm'],
                                                    target=target, worker=worker, benchmark=benchmark)
        return {'status':'native_constructor_verified','algorithm':algorithm.name,'worker':worker_spec['type'],
                'evolve_scope':native_adapter.algorithms.editable_scope(algorithm),'model_requests':0}



async def execute(args):
    from trustrsi.cny_budget import CashScope
    from trustrsi.deepseek_debug import DebugBudget, MODEL
    from trustrsi.deepseek_anthropic import DeepSeekAnthropicProvider
    from trustrsi.native_container import bind_miniagent
    from trustrsi.claude_container import bind_claude_code
    from trustrsi.native_llm import bind_llm
    from trustrsi.searchqa_deepseek_dev import SearchQAFlashTransport

    runner_path = native_adapter.runner_path()
    harnesses = native_adapter.harnesses
    spec = load_spec(args.config, getattr(args, 'overrides', ()))
    if args.action == 'run' and spec.get('frozen'):
        raise ValueError('A recipe with frozen snapshots requires compose evaluate')
    resume_plan=None
    if spec.get('resume_from'):
        if spec.get('frozen') or spec.get('cached_audits') or args.action=='evaluate':
            raise ValueError('Sealed continuation cannot be mixed with frozen/cache overrides')
        from trustrsi.protocols.recovery import inspect_sealed_run
        resume_plan=inspect_sealed_run(spec['resume_from'],spec)
        from trustrsi.protocols.resume_preflight import require_reconciled_dispatch
        require_reconciled_dispatch(resume_plan,spec)
    retry_requested = 'fixed_retry' in spec
    evaluators = (() if retry_requested else
                  audit_plugins(spec.get('evaluators',['native-paired-utility']),Path('.'),component_root=args.root))
    for evaluator in evaluators:
        check = getattr(evaluator, 'validate_recipe', None)
        if check is not None:
            check(spec)
    if spec.get('cached_audits') and not spec.get('frozen'):
        raise ValueError('Cached audit observations require sealed frozen evaluation')
    source_bench = create_benchmark(spec['source'])
    if not (spec.get('frozen') or resume_plan or args.action == 'evaluate'):
        reason = source_score_incompatibility(spec['algorithm']['name'], source_bench.name, source_bench.primary_metric)
        if reason:
            raise IncompatibleConfiguration(spec['algorithm']['name'], [reason])
    source_splits = source_bench.load()
    if not source_splits['train'] or source_splits['test']:
        raise ValueError('Native optimizer must load nonempty train data and no test tasks')
    source_rows = tuple(source_splits['train'])+tuple(source_splits['dev'])
    if len({task.task_id for task in source_rows}) != len(source_rows):
        raise ValueError('Duplicate source task IDs')
    membership = {'source': {key:[task.task_id for task in rows] for key,rows in source_splits.items()}}
    capability_pools={'source':source_rows}
    audit_benchmarks = []
    for audit in spec['audits']:
        bench = create_benchmark(audit['benchmark'])
        audit_benchmarks.append(bench)
        splits = bench.load()
        if not splits['test'] or splits['train'] or splits['dev']:
            raise ValueError('Native audit loader must load only heldout developer tasks')
        validate_holdout(splits['test'], source_rows)
        membership[audit['name']] = [task.task_id for task in splits['test']]
        capability_pools[audit['name']]=tuple(splits['test'])
    schedule = AuditSchedule(**spec.get('audit_schedule', {'frozen_repeats': int(spec.get('frozen_control', False))}))
    frozen_source = resume_plan.get('frozen_source') if resume_plan else None
    frozen_reference = spec.get('frozen') or {}
    if (frozen_reference.keys() & {'banking_audit_max_steps', 'banking_audit_tool_channels'}
            and not frozen_reference.get('source_run')):
        raise ValueError('Extended Banking audits require a sealed source run')
    if frozen_reference.get('source_run'):
        from trustrsi.protocols.recovery import verify_frozen_source
        frozen_source = verify_frozen_source(spec, membership, args.image,
                                             native_adapter.version(require_supported=True).commit)
    retry_plan = None
    if retry_requested:
        from .fixed_retry import inspect_fixed_retry

        retry_plan = inspect_fixed_retry(spec, frozen_source, membership, audit_benchmarks, args.action)
    validate_session(evaluators, schedule, audit_benchmarks,
                     independent_holdout=not spec.get('frozen') or frozen_source is not None, algorithm=spec['algorithm']['name'])
    from trustrsi.composition_capabilities import runtime_capabilities
    from trustrsi.integrations.flashrsi.runtime.environments import PreparedEnvironments
    environments=PreparedEnvironments(spec.get('environments',[]),capability_pools,
                                     Path(args.root).resolve()/'runs'/(args.job_id or 'preflight'),
                                     native_benchmarks=(source_bench, *audit_benchmarks))
    capabilities=runtime_capabilities(spec,capability_pools,environments.bindings)
    capabilities['prepared_environments']=environments.receipts
    budget = DebugBudget(**spec['budget'])
    cap_units = spec.get('accounting_cap_units', 60_000_000_000)
    if type(cap_units) is not int or not 0 < cap_units < 2**60:
        raise ValueError('accounting_cap_units must be a positive integer')
    from trustrsi.searchqa_formal import TEXT_METHODS
    frozen_only = bool(resume_plan) or args.action=='evaluate' or (args.action=='plan' and 'frozen' in spec)
    worker_spec = ({'type':'none'} if frozen_only else spec.get('worker',
                    {'type':'llm' if spec['algorithm']['name'] in TEXT_METHODS else 'miniagent'}))
    if (worker_spec.get('type') not in (('none',) if frozen_only else ('llm','miniagent')) or
            worker_spec.keys()-{'type','image','max_turns','timeout','instruction','output_format','skill_path_guidance'}):
        raise ValueError('Development workers must be native LLM or isolated MiniAgent')
    guidance=worker_spec.get('skill_path_guidance',False)
    if type(guidance) is not bool or (guidance and (worker_spec['type']!='llm' or spec['algorithm']['name']!='skillopt')):
        raise ValueError('Skill path guidance requires a native SkillOpt text worker')
    output_format=worker_spec.get('output_format','native')
    if (output_format not in ('native', 'modular_json_suffix', 'modular_json_envelope')
            or (output_format != 'native' and spec['algorithm']['name'] != 'modular_rsi')):
        raise ValueError('Worker format adapters require explicit ModularRSI configuration')
    if worker_spec['type'] == 'llm' and spec['algorithm']['name'] not in TEXT_METHODS:
        raise IncompatibleConfiguration(spec['algorithm']['name'], ['This native algorithm needs an editing worker'])
    if worker_spec['type']=='miniagent' and not re.fullmatch(r'sha256:[0-9a-f]{64}',worker_spec.get('image','')):
        raise ValueError('The directory-editing worker requires its own immutable MiniAgent image')
    if (type(worker_spec.get('max_turns',22)) is not int or not 1<=worker_spec.get('max_turns',22)<=128
            or type(worker_spec.get('timeout',1200)) is not int or not 1<=worker_spec.get('timeout',1200)<=3600):
        raise ValueError('Invalid development worker turn or runtime cap')
    if not isinstance(worker_spec.get('instruction',''),str) or len(worker_spec.get('instruction',''))>8192:
        raise ValueError('Worker instruction must be bounded text')
    checked = native_preflight(spec,source_bench,budget,worker_spec)
    plan = {**spec, 'job_id':args.job_id, 'runs_formal_eval': False, 'upstream_inventory_counts':
            {key: len(value) for key, value in native_inventory().items()},
            'input_membership':membership,
            'budget_scope':'per transport token/request ceilings; shared accounting cap across transports',
            'accounting_cap_units':cap_units,
            'total_request_ceiling':budget.requests*(1 + (spec['harness'] in ('claude_code','codex'))
                                                     + environments.uses_host_judge + environments.uses_host_simulator),
            'maximum_audit_batches':len(spec['audits'])*(2*schedule.repeats + schedule.frozen_repeats
                                    + len(schedule.checkpoint_indices)),
            'native_runner_sha256': digest(runner_path), 'adapter_sha256': _composition_digest(),
            'resolved_worker':worker_spec,
            'native_preflight':checked, 'runtime_capabilities':capabilities,
            'execution_scope': 'native harness loops with explicitly prepared task environments; unknown environments fail before inference'}
    if frozen_source:
        plan['verified_frozen_source'] = frozen_source
        if resume_plan:
            plan['resumed_frozen_audit'] = True
    if retry_plan:
        plan['fixed_retry_contract'] = retry_plan.manifest()
    root = Path(args.root).resolve()
    version = native_adapter.version(require_supported=True)
    upstream = version.checkout
    plan['upstream_commit'] = version.commit
    plan['upstream_checkout'] = str(upstream)
    first_call = None
    if spec.get('first_source_call'):
        if resume_plan or spec.get('invocation_prefix') or spec.get('frozen') or args.action=='evaluate':
            raise ValueError('First source recovery requires a fresh evolution run')
        from trustrsi.integrations.flashrsi.source_recovery import prepare_first_source_call
        first_call = prepare_first_source_call(spec['first_source_call'],spec,args.image,version.commit)
        budget = first_call.remaining_budget(budget)
        cap_units -= first_call.spent
        if cap_units <= 0 or min(budget.requests, budget.input_tokens, budget.output_tokens) <= 0:
            raise ValueError('Original development budget is exhausted')
        plan['source_replay_budget'] = {'previous_requests':first_call.request_count,
            'previous_input_tokens':first_call.input_tokens,'previous_output_tokens':first_call.output_tokens,
            'remaining_requests':budget.requests,'remaining_input_tokens':budget.input_tokens,
            'remaining_output_tokens':budget.output_tokens}
    prefix = first_call.prior if first_call else None
    codex_prefix = None
    environment_prefix = None
    if spec.get('invocation_prefix'):
        if frozen_only or spec.get('cached_audits'):
            raise ValueError('Invocation prefix applies to source evolution only')
        from trustrsi.evidence.invocation_prefix import InvocationPrefix
        binding = spec['invocation_prefix']
        if 'replayed_source' in binding or 'editor_stop' in binding:
            from trustrsi.evidence.codex_prefix import CodexReplayedSourcePrefix
            codex_prefix = prefix = CodexReplayedSourcePrefix(binding, spec, args.image, version.commit)
        elif 'reconstruction' in binding or 'call_limit_retry' in binding:
            from trustrsi.evidence.codex_prefix import CodexSourcePrefix
            codex_prefix = prefix = CodexSourcePrefix(binding, spec, args.image, version.commit)
        else:
            from trustrsi.integrations.flashrsi.source_recovery import prepare_environment_prefix
            environment_prefix = await prepare_environment_prefix(binding, spec, args.image, version.commit)
            prefix = environment_prefix or InvocationPrefix(binding, spec, args.image, version.commit)
        if hasattr(prefix, 'usage'):
            budget = prefix.remaining_budget(budget)
            cap_units -= prefix.spent
            if cap_units <= 0 or min(budget.requests, budget.input_tokens, budget.output_tokens) <= 0:
                raise ValueError('Original development budget is exhausted')
            plan['replayed_usage'] = {**prefix.usage, 'accounted_units': prefix.spent}
    if args.image:
        from trustrsi.integrations.flashrsi.runtime.validation import preflight_native_image
        if spec['harness']=='codex' and spec.get('target',{}).get('container_sandbox') is not True:
            raise IncompatibleConfiguration('codex-runtime',['Set target.container_sandbox=true for the isolated Linux Docker runner; native Seatbelt is macOS-only'])
        preflight_native_image(args.image,spec['harness'])
    if args.action == 'plan':
        if capabilities['status'] != 'supported_by_bounded_runtime':
            error = IncompatibleConfiguration('compose', [item['code'] for item in capabilities['blockers']])
            error.result['plan'] = plan
            raise error
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return
    if capabilities['status']!='supported_by_bounded_runtime':
        raise IncompatibleConfiguration('compose', [item['code'] for item in capabilities['blockers']])
    if resume_plan and args.image != resume_plan['manifest']['image']:
        raise ValueError('Continuation must retain the original target image')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', args.image or ''):
        raise ValueError('An immutable local runtime image is required')
    directory = root/'runs'/args.job_id
    directory.mkdir(parents=True, mode=0o700)
    write_json(directory/'manifest.json', {**plan, 'image': args.image})
    write_json(directory/'status.json', {'status': 'running', 'scope': 'development_only'})
    try:
        frozen = spec.get('frozen') if args.action=='evaluate' else None
        if args.action=='evaluate' and not frozen:
            raise ValueError('Frozen evaluation requires explicit seed and snapshot hashes')
        seed = (native_adapter.snapshots.materialize_seed(resume_plan['snapshots']['initial'],directory/'seed') if resume_plan
                else Path(frozen['seed_dir']) if frozen else harnesses.create_seed(spec['harness'], directory/'seed'))
        if spec.get('controlled_instruction') and not frozen and not resume_plan:
            harnesses.append_instruction(spec['harness'], seed, spec['controlled_instruction'])
        cash = CashScope(directory/'accounting', args.job_id, cap_units, create=True)
        jobs = [args.job_id+'-chat', args.job_id+'-messages', args.job_id+'-responses']
        if environments.uses_host_judge:
            jobs.append(args.job_id+'-judge')
        if environments.uses_host_simulator:
            jobs.append(args.job_id+'-simulator')
        cash.register_jobs(jobs)
        provider = cash.provider(directory/'provider-chat', args.job_id+'-chat', budget=budget, timeout=180)
        judge_provider = (cash.provider(directory/'provider-judge', args.job_id+'-judge', budget=budget, timeout=180)
                          if environments.uses_host_judge else None)
        simulator_provider = (
            cash.provider(directory/'provider-simulator', args.job_id+'-simulator', budget=budget, timeout=180)
            if environments.uses_host_simulator else None)
        messages_provider = (DeepSeekAnthropicProvider(directory/'provider-messages', args.job_id+'-messages',
                             budget, timeout=180, cash_scope=cash) if spec['harness']=='claude_code' else None)
        from trustrsi.integrations.flashrsi.runtime.responses import DeepSeekResponsesProvider
        responses_provider = (DeepSeekResponsesProvider(directory/'provider-responses',args.job_id+'-responses',
                              budget,timeout=180,cash_scope=cash) if spec['harness']=='codex' else None)
        worker_prefix = environment_prefix or codex_prefix or (first_call.prior if first_call else None)
        worker_provider = worker_prefix.worker_transport(provider) if worker_prefix else provider
        if getattr(prefix,'path_feedback',None):
            worker_provider = prefix.path_feedback.transport(provider)
        source_gate = None
        if getattr(prefix, 'archived_claude_source', False) and prefix.tails:
            source_gate, = prefix.tails.values()
            worker_provider = source_gate.guard_worker(worker_provider, spec.get('target', {}).get('timeout', 300))
        wire = SearchQAFlashTransport(worker_provider)
        llm = {'model_name': MODEL, 'api_key': 'no-secret', 'base_url': 'http://model-gateway/v1',
               'max_tokens': budget.per_call_output}
        source_judges = getattr(first_call, 'source_judges', None)
        replay_judge = source_judges.bind(judge_provider) if source_judges else None

        async def task_environment(agent, task, *, simulator_override=None, judge_override=None):
            simulator = simulator_provider if simulator_override is None else simulator_override(simulator_provider)
            judge = judge_provider if judge_override is None else judge_override
            return await environments.run(agent, task, host_judge=judge, host_simulator=simulator)

        async def replay_source_environment(agent, task):
            return await task_environment(agent, task, judge_override=replay_judge)

        def target(role):
            # Native container names have a bounded slug; preserve legacy names when they fit.
            role_slug = execution_role_slug(role)
            config = target_config(spec['harness'], seed, llm, spec.get('target'))
            if spec['harness'] == 'claude_code':
                replay = prefix if role == 'source' and getattr(prefix, 'archived_claude_source', False) else None
                audit_tail = (resume_plan.get('swe_claude_audit_tail') or
                              resume_plan.get('math_claude_audit_tail') or
                              resume_plan.get('bfcl_claude_audit_tail') or
                              resume_plan.get('spreadsheet_claude_audit_tail') or
                              resume_plan.get('workbench_claude_audit_tail') or
                              resume_plan.get('web_claude_audit_tail')) if resume_plan else None
                if resume_plan and (banking := resume_plan.get('banking_audit_tail')) and role == banking[0]:
                    audit_tail = getattr(banking[1], 'claude_continuation', None) or audit_tail
                if audit_tail and role == audit_tail.role:
                    replay = audit_tail
                agent = bind_claude_code(native_adapter.create_agent(spec['harness'], config), image=args.image,
                    provider=messages_provider, artifact_dir=directory/'invocations', upstream=upstream, role=role_slug,
                    prefix=replay, source_gate=source_gate)
            elif spec['harness'] in SNAPSHOT_HARNESSES:
                audit_tail = (resume_plan.get('spreadsheet_audit_tail') or
                              resume_plan.get('final_control_tail') or
                              resume_plan.get('bfcl_opencode_audit_tail') or
                              resume_plan.get('jobbench_audit_tail') or
                              resume_plan.get('gdpval_audit_tail') or
                              resume_plan.get('officeqa_audit_tail') or
                              resume_plan.get('public_web_chat_audit_tail') or
                              resume_plan.get('retrieval_audit_tail') or
                              resume_plan.get('appworld_frozen_budget_tail') or
                              resume_plan.get('livemath_openclaw_audit_tail')) if resume_plan else None
                if audit_tail is not None and audit_tail.role != role:
                    audit_tail = None
                target_tail = (first_call or getattr(environment_prefix, "partial_target", None)
                               if role == "source" else audit_tail)
                if prepare_config := getattr(audit_tail, "prepare_target_config", None):
                    config = prepare_config(config)
                replay = prefix if role == 'source' and environment_prefix is None else None
                finance_prefix = resume_plan.get('finance_audit_prefix') if resume_plan else None
                if finance_prefix and role == finance_prefix.role:
                    replay = finance_prefix
                agent = bind_snapshot_harness(native_adapter.create_agent(spec['harness'], config), image=args.image,
                    provider=responses_provider or wire, artifact_dir=directory/'invocations', upstream=upstream, role=role_slug,
                    prefix=replay, first_call=target_tail)
            else:
                replay = (getattr(environment_prefix, 'miniagent_prefix', None) if environment_prefix else prefix
                          ) if role == 'source' else None
                audit_tail = (resume_plan.get('spreadsheet_audit_tail') or
                              resume_plan.get('gdpval_audit_tail') or
                              resume_plan.get('appworld_mini_audit_tail') or
                              resume_plan.get('library_audit_tail') or
                              resume_plan.get('swe_mini_audit_tail')) if resume_plan else None
                if audit_tail and audit_tail.role == role:
                    replay = audit_tail
                agent = bind_miniagent(native_adapter.create_agent(spec['harness'], config), image=args.image,
                    provider=wire, artifact_dir=directory/'invocations', role=role_slug, prefix=replay)
            runtime = environment_prefix.bind(task_environment) if environment_prefix and role == 'source' else task_environment
            if audit_tail and role == audit_tail.role and (bind_environment := getattr(audit_tail, 'bind_environment', None)):
                runtime = bind_environment(runtime)
            if replay_judge and role == 'source':
                runtime = replay_source_environment
            if resume_plan and resume_plan.get('banking_audit_tail'):
                interrupted_role, tail = resume_plan['banking_audit_tail']
                if role == interrupted_role:
                    runtime = tail.bind(runtime)
            harnesses.bind_environment(agent, runtime)
            return agent

        def benchmark(config):
            return create_benchmark(config, directory=directory, component_root=root)

        audits = [AuditSpec(row['name'], row['benchmark']) for row in spec['audits']]
        if not retry_plan:
            session = TrustSession(directory/'trust',evaluators=audit_plugins(
                        spec.get('evaluators',['native-paired-utility']),directory/'trust',component_root=root),
                        frozen_control=spec.get('frozen_control',False),
                        schedule=schedule if 'audit_schedule' in spec else None)
        if resume_plan:
            from trustrsi.protocols.recovery import resume_sealed_audits
            result=await resume_sealed_audits(session,resume_plan,audits,target,benchmark,source_rows)
        elif frozen:
            snapshots = {}
            for role in ('initial', 'selected'):
                source = Path(frozen[role]['path'])
                snapshots[role] = native_adapter.snapshots.load_verified(
                    source, checksum=frozen[role]['sha256'], error_message='Frozen source snapshot hash mismatch',
                )
            if retry_plan:
                retry_directory = directory / 'fixed-retry'
                retry_result = await retry_plan.run(
                    retry_directory, snapshots['initial'], source_bench,
                    [(audit.name, benchmark(audit.benchmark)) for audit in audits], target,
                )
                result = {'fixed_retry': retry_result,
                          'reference_snapshots': {role: snap.id for role, snap in snapshots.items()}}
            else:
                from trustrsi.composition_recovery import read_cache
                cached=read_cache(spec,audits,benchmark)
                write_json(directory/'audit-reuse.json',{'reused_roles':spec.get('cached_audits',[]),
                            'source':spec.get('recovery'),'new_inference_roles':spec.get('recovery',{}).get('remaining_roles')})
                result = await session.audit(snapshots['initial'], snapshots['selected'], audits, target, benchmark,
                                             cached_pairs=cached or None, source_tasks=source_rows if frozen_source else None)
        else:
            source_target=target('source')
            if worker_spec['type']=='llm':
                instruction=worker_spec.get('instruction','')
                if guidance:
                    patterns = ', '.join(source_target.component_rules['skill'])
                    instruction += f' Use the exact writable skill path patterns from this harness: {patterns}. Keep these paths when merging edits.'
                worker = bind_llm(harnesses.text_worker(
                    {'name': 'llm', 'type': 'llm', 'timeout': 180, 'max_retries': 0, 'llm': llm}),
                    wire, instruction=instruction)
            else:
                worker_seed = harnesses.create_seed('miniagent', directory/'worker-seed')
                if worker_spec.get('instruction'):
                    with (worker_seed/'prompts/system.md').open('a') as stream:
                        stream.write('\n'+worker_spec['instruction']+'\n')
                settings = {'name':'miniagent','type':'agent','source_dir':str(worker_seed),
                            'max_turns':worker_spec.get('max_turns',22),'timeout':worker_spec.get('timeout',1200),
                            'llm':{**llm,'llm_max_retries':1}}
                worker = bind_miniagent(native_adapter.create_agent('miniagent', settings),image=worker_spec['image'],
                         provider=wire,artifact_dir=directory/'invocations',role='worker',
                         prefix=prefix if getattr(prefix, 'replay_worker_invocations', True) else None,
                         modular_worker=spec['algorithm']['name']=='modular_rsi')
            recover_native_json = prefix is not None and spec['algorithm']['name']=='modular_rsi' and output_format=='native'
            if output_format!='native' or recover_native_json:
                from trustrsi.integrations.flashrsi.workers import bind_modular_json_suffix
                worker=bind_modular_json_suffix(worker,directory/'worker-normalizations',
                                                envelope=output_format=='modular_json_envelope',
                                                replay_contract=prefix is not None and prefix.legacy_modular_contract,
                                                prefix=prefix if recover_native_json else None,
                                                allow_identical_repeat=getattr(prefix, 'normalize_duplicate_reply', False),
                                                legacy_retry=getattr(prefix, 'replaying_legacy_worker_retry', None))
            algorithm = native_adapter.create_algorithm(
                spec['algorithm']['name'], spec['algorithm'],
                target=source_target, worker=worker, benchmark=benchmark(spec['source']),
            )
            session._audit_archive_factory = getattr(prefix, 'audit_archive', None)
            result = await session.evolve(algorithm, audits, target, benchmark)
            if first_call is not None and not first_call.used:
                raise ValueError('Native run did not consume the interrupted source request')
            if prefix is not None:
                prefix.verify_history(directory/'trust')
        ledgers = {**{('source:'+key):value for key,value in (resume_plan['ledgers'] if resume_plan else {}).items()},
                   'chat': provider.summary()}
        if responses_provider:
            ledgers['responses'] = responses_provider.summary()
        if messages_provider:
            ledgers['messages'] = messages_provider.summary()
        if judge_provider:
            ledgers['judge'] = judge_provider.summary()
        if simulator_provider:
            ledgers['simulator'] = simulator_provider.summary()
        if any(row['state']!='success' for key,ledger in ledgers.items() if not key.startswith('source:') for row in ledger['calls']):
            raise ValueError('Incomplete official inference receipts')
        if retry_plan:
            result['audits'] = retry_plan.metrics(retry_directory, retry_result, ledgers)
        outcome = audit_outcome(result['audits'])
        write_json(directory/'result.json', {**outcome, 'runs_formal_eval': False,
                   'result': result, 'ledgers': ledgers})
        write_json(directory/'status.json', {**outcome, 'scope': 'development_only'})
        return 3 if outcome['status'] == 'incomplete' else 0
    except Exception as exc:
        status = 'invalid' if isinstance(exc, IncompatibleConfiguration) else 'failed'
        write_json(directory/'status.json', {'status': status, 'error_type': type(exc).__name__, 'error': str(exc)})
        if isinstance(exc, IncompatibleConfiguration):raise
        raise ExecutionFailure(exc, directory) from exc
