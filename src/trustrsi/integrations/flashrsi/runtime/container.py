"""Execute native Python harnesses without exposing credentials or host tools."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import tempfile
import types
import yaml

from trustrsi.legacy.native_container import InferenceSocket, NativeSandbox
from trustrsi.provider import write_json
from . import SNAPSHOT_HARNESSES, prompt_with_tool_contract
from .trajectory_wire import decode_trajectory
from .validation import infrastructure_issues,preflight_native_image,isolated_candidate_error,CandidateExecutionFailure


def bind_snapshot_harness(agent, *, image, provider, artifact_dir, upstream, role, prefix=None, first_call=None):
    from flashrsi.core import Trajectory

    llm = agent.config['llm']
    if (agent.name not in SNAPSHOT_HARNESSES or llm['model_name'] != 'deepseek-flash'
            or llm['api_key'] != 'no-secret' or llm['base_url'] != 'http://model-gateway/v1'
            or not re.fullmatch(r'[a-z][a-z0-9-]{0,20}', role)):
        raise ValueError('Expected a supported native harness with the official isolated model route')
    dest = Path(artifact_dir)
    dest.mkdir(parents=True, exist_ok=True)
    if agent.name=='codex' and (agent.config.get('_trust_container_sandbox') is not True or agent.config.get('sandbox')!='danger-full-access'):
        raise ValueError('Codex Linux execution requires explicit target.container_sandbox=true; isolation is enforced by the dedicated Docker runner')
    preflight_native_image(image,agent.name)
    sequence = 0
    initial_snapshot = agent.snapshot.id
    failed_candidate = getattr(prefix, 'failed_candidate', None)

    def checked_trajectory(instance, document, *, witnessed_candidate_failure=False):
        expected = {n: sha256(v.content).hexdigest() for n, v in instance.snapshot.files.items()}
        if document['usage'].get('trustrsi_materialized_files') != expected:
            raise ValueError('Selected snapshot resources were not materialized exactly')
        if infrastructure_issues(document):
            raise RuntimeError('Native tool environment failed: '+str(infrastructure_issues(document)))
        if document['status'] != 'finished' and not witnessed_candidate_failure:
            raise RuntimeError('Native trajectory failed: ' + str(document.get('error_message'))[:1500])
        return Trajectory(**document)

    def execute(instance, prompt, working_dir):
        nonlocal sequence
        if working_dir is not None:
            raise ValueError('Target binding is read-only; use the isolated editing Worker')
        sequence += 1
        ident = f'{role}-{sequence:06d}'
        continuation = None
        if first_call:
            for_invocation = getattr(first_call, 'for_invocation', None)
            continuation = for_invocation(ident) if for_invocation else (
                first_call if ident == first_call.invocation else None)
        output = dest / ident
        output.mkdir()
        context=getattr(instance,'_trust_environment_context',None)
        environment=context.get() if context is not None else None
        original_prompt=prompt
        if environment is not None:prompt=environment.task_prompt(prompt)
        prompt=prompt_with_tool_contract(prompt, instance.config)
        payload = {'prompt': prompt, 'snapshot_id': instance.snapshot.id, 'config': dict(instance.config),
                   'adapter': f'{type(instance).__module__}.{type(instance).__name__}'}
        if instance.config.get('_trust_container_sandbox'):
            payload['execution_boundary']={'backend':'Docker','network':'none','user':'65534:65534',
                'read_only_root':True,'cap_drop':'ALL','no_new_privileges':True,
                'workspace':'read_only_disposable_bundle','writable':'container_tmpfs',
                'native_sandbox_setting':instance.config['sandbox']}
        if prompt != original_prompt:
            payload['original_prompt'] = original_prompt
        if environment is not None:
            payload['environment'] = environment.identity
        if prefix is not None:
            cached = prefix.take(output, payload)
            if cached is not None:
                return checked_trajectory(instance, cached, witnessed_candidate_failure=(
                    failed_candidate is not None and output.name == failed_candidate.invocation))
        write_json(output / 'input.json', payload)
        with tempfile.TemporaryDirectory(prefix='trustrsi-harness-') as tmp:
            root = Path(tmp)
            bundle = root / 'bundle'
            bundle.mkdir()
            shutil.copytree(instance.files_dir, bundle / 'harness')
            (bundle / 'harness/components.yaml').write_text(yaml.safe_dump(
                {k: list(v) for k, v in instance.component_rules.items()}, sort_keys=False))
            shutil.copytree(Path(upstream) / 'flashrsi', bundle / 'flashrsi',
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            prepare_bundle = getattr(continuation, 'prepare_bundle', None)
            if prepare_bundle:
                prepare_bundle(bundle)
            shutil.copyfile(Path(__file__).with_name('entry.py'), bundle / 'entry.py')
            shutil.copyfile(Path(__file__).with_name('trajectory_wire.py'), bundle / 'trajectory_wire.py')
            from trustrsi.legacy import claude_entry
            shutil.copyfile(claude_entry.__file__, bundle / 'relay.py')
            # Per-task tools live outside the inherited snapshot. Its complete
            # file hash is still checked after the original Agent constructor.
            if environment is not None:environment.install_bundle(bundle/'environment')
            write_json(bundle / 'request.json', payload)
            for path in [bundle, *bundle.rglob('*')]:
                path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
            invoke = continuation.bind(output,payload,provider.invoke) if continuation else provider.invoke
            tool_handler = environment.call if environment is not None else None
            bind_tools = getattr(continuation, 'bind_tool_handler', None)
            if bind_tools:
                tool_handler = bind_tools(tool_handler)
            limits = getattr(prefix, 'call_limits', {})
            socket_options = {'max_calls': limits[ident]} if ident in limits else {}
            with InferenceSocket(root / 'model.sock', invoke, ident, model='deepseek-flash',
                                 buffer_chat_stream=instance.name == 'pi',
                                 buffer_responses_stream=instance.name == 'codex',
                                 tool_handler=tool_handler,
                                 **socket_options) as wire:
                sandbox = NativeSandbox(image=image, model_socket=wire.path, memory_mib=1024, tmpfs_mib=256,
                                        process_cpu_seconds=instance.config.get('_trust_process_cpu_seconds'))
                result = sandbox.run_process(['python', '-B', '/workspace/entry.py'],
                    name='ftrsi-snapshot-' + ident, workdir=bundle, timeout=instance.config.get('timeout', 600))
            write_json(output / 'process.json', {'returncode': result.returncode, 'stderr': result.stderr,
                                                 'inference_calls': wire.calls, 'wire_errors': wire.errors,
                                                 'buffered_chat_requests': wire.buffered_requests})
        if result.returncode:
            raise RuntimeError('Native snapshot container failed: ' + result.stderr[-1500:])
        if continuation and not continuation.used:
            raise ValueError('Source trajectory ended before all settled tool calls matched')
        document = decode_trajectory(result.stdout)
        write_json(output / 'result.json', {'input_sha256': sha256(json.dumps(payload, sort_keys=True, default=dict).encode()).hexdigest(),
                                            'document': document})
        witnessed = (failed_candidate is not None and not wire.calls and not wire.errors
                     and failed_candidate.matches(instance.snapshot.id, document))
        isolated = isolated_candidate_error(document, role=role,
            snapshot=instance.snapshot.id, initial_snapshot=initial_snapshot,
            calls=wire.calls, wire_errors=wire.errors)
        if isolated:
            raise CandidateExecutionFailure(checked_trajectory(instance, document, witnessed_candidate_failure=True))
        return checked_trajectory(instance, document, witnessed_candidate_failure=witnessed)

    async def run(instance, prompt, working_dir=None):
        task = asyncio.create_task(asyncio.to_thread(execute, instance, prompt, working_dir))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    agent._run = types.MethodType(run, agent)
    return agent
