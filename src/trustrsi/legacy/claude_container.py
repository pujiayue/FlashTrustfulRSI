"""Bind native FlashRSI ClaudeCode rollouts to isolated, inference-only workers."""

import asyncio
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import tempfile
import types
import yaml

from .deepseek_anthropic import AnthropicSocket
from .native_container import NativeSandbox
from .provider import write_json


def task_tool_config(config, environment, native_tools):
    """Keep task operations on their audited relay and explicitly declare scratch primitives."""
    configured = dict(config)
    if environment is None:
        return configured
    scratch = getattr(environment, 'claude_scratch_tools', () if native_tools else ('Bash',))
    for key in ('tools', 'allowed_tools'):
        basic = [name for name in config.get(key, ('Read', 'Glob', 'Grep', 'Skill')) if name != 'Bash']
        configured[key] = list(dict.fromkeys([*basic, *scratch]))
    if native_tools and 'Bash' not in scratch:
        configured['disallowed_tools'] = list(dict.fromkeys([*config.get('disallowed_tools', ()), 'Bash']))
    return configured


def bind_claude_code(agent, *, image, provider, artifact_dir, upstream, role, prefix=None, source_gate=None):
    from flashrsi.core import Trajectory
    from trustrsi.integrations.flashrsi.runtime import prompt_with_tool_contract

    if (agent.config['llm']['model_name']!='deepseek-flash' or agent.config['llm']['api_key']!='no-secret'
            or agent.config['llm']['base_url']!='http://model-gateway'
            or not re.fullmatch(r'[a-z][a-z0-9-]{0,20}',role)):
        raise ValueError('Expected the official development model and a credential-free local route')
    dest = Path(artifact_dir)
    dest.mkdir(parents=True,exist_ok=True)
    sequence = 0

    def checked_trajectory(instance, document):
        if document['status'] != 'finished':
            raise RuntimeError('Native ClaudeCode trajectory failed: ' + str(document.get('error_message'))[:1500])
        expected = {name: sha256(entry.content).hexdigest() for name, entry in instance.snapshot.files.items()}
        if document['usage'].get('ftrsi_materialized_files') != expected:
            raise ValueError('The native container did not materialize the selected resource files')
        return Trajectory(**document)

    def execute(instance,prompt,working_dir):
        nonlocal sequence
        if working_dir is not None:
            raise ValueError('This Claude Code binding supports read-only target rollouts')
        sequence += 1
        ident = f'{role}-{sequence:06d}'
        output = dest/ident
        output.mkdir()
        context=getattr(instance,'_trust_environment_context',None)
        environment=context.get() if context is not None else None
        native_tools = bool(environment is not None and getattr(environment, 'claude_mcp', False))
        original_prompt=prompt
        if native_tools:
            if instance.config.get('_trust_tool_contract_reminder'):
                keys=', '.join('mcp__trustrsi_task__'+name for name in environment.claude_schemas)
                prompt=('Use the task MCP tools for this workspace: '+keys+
                        '. Only these operate the task files. Finish after submitting the requested change.\n\n'+prompt)
            prompt = environment.claude_prompt + '\n\nUser task:\n' + prompt
        elif environment is not None:
            prompt = environment.task_prompt(prompt)
        prompt=prompt_with_tool_contract(prompt, instance.config)
        config = task_tool_config(instance.config, environment, native_tools)
        payload = {'prompt':prompt,'snapshot_id':instance.snapshot.id,'config':config,'editing':False}
        if environment is not None:payload['environment']=environment.identity
        if prompt != original_prompt:payload['original_prompt']=original_prompt
        if native_tools:payload['task_tool_schemas'] = environment.claude_schemas
        if prefix is not None:
            cached = prefix.take(output, payload)
            if cached is not None:
                return checked_trajectory(instance, cached)
        continuation = prefix.tails.get(ident) if prefix is not None else None
        timeout = instance.config.get('timeout', 300)
        if source_gate is not None and continuation is None:
            source_gate.wait_for_resume(timeout)
        transport = continuation.transport(provider, output) if continuation is not None else provider
        write_json(output/'input.json',payload)
        with tempfile.TemporaryDirectory(prefix='ftrsi-claude-') as tmp:
            root = Path(tmp)
            bundle = root/'bundle'
            bundle.mkdir()
            shutil.copytree(instance.files_dir,bundle/'harness')
            (bundle/'harness/components.yaml').write_text(yaml.safe_dump(
                {key:list(value) for key,value in instance.component_rules.items()},sort_keys=False))
            shutil.copytree(Path(upstream)/'flashrsi',bundle/'flashrsi',
                            ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            shutil.copyfile(Path(__file__).with_name('claude_entry.py'),bundle/'entry.py')
            if environment is not None and (not native_tools or 'Bash' in getattr(environment,'claude_scratch_tools',())):
                environment.install_bundle(bundle/'environment')
            request = {'prompt':prompt, 'config':config}
            if native_tools:request['task_tool_schemas'] = environment.claude_schemas
            if native_tools and getattr(environment, 'claude_denied_tools', ()):
                request['denied_task_tools'] = list(environment.claude_denied_tools)
            write_json(bundle/'request.json',request)
            for path in [bundle,*bundle.rglob('*')]:
                path.chmod(0o755 if path.is_dir() or path.stat().st_mode&0o111 else 0o644)
            try:
                with AnthropicSocket(root/'model.sock',transport,ident,
                                     tool_handler=environment.call if environment is not None else None) as wire:
                    sandbox = NativeSandbox(image=image,model_socket=wire.path)
                    result = sandbox.run_process(['python','-B','/workspace/entry.py'],name='ftrsi-claude-'+ident,
                                                 workdir=bundle,timeout=timeout)
            finally:
                if continuation is not None:
                    continuation.ready.set()
            write_json(output/'process.json',{'returncode':result.returncode,'stderr':result.stderr,'inference_calls':wire.calls})
        if result.returncode:
            raise RuntimeError('Native ClaudeCode container failed: '+result.stderr[-1500:])
        document = json.loads(result.stdout)
        write_json(output/'result.json',{'input_sha256':sha256(json.dumps(payload,sort_keys=True,default=dict).encode()).hexdigest(),
                                         'document':document})
        if continuation is not None and len(continuation.restored) != len(continuation.expected):
            raise ValueError('Claude source continuation did not consume every settled turn')
        return checked_trajectory(instance, document)

    async def run(instance,prompt,working_dir=None):
        task = asyncio.create_task(asyncio.to_thread(execute,instance,prompt,working_dir))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    agent._run = types.MethodType(run,agent)
    return agent
