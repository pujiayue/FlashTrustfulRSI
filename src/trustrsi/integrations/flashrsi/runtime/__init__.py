"""Isolated execution of selected native harness snapshots."""

CHAT_HARNESSES = frozenset({'opencode', 'openclaw', 'hermes', 'pi'})
SNAPSHOT_HARNESSES = CHAT_HARNESSES | {'codex'}
CONTEXT_HARNESSES = SNAPSHOT_HARNESSES | {'miniagent', 'claude_code'}

TOOL_REMINDER_HARNESSES = SNAPSHOT_HARNESSES | {'claude_code'}


def execution_role_slug(role):
    """Preserve the historical bounded runtime label, including long audit roles."""
    from hashlib import sha256

    return role if len(role)<=21 else f'{role[:8]}-{sha256(role.encode()).hexdigest()[:12]}'


def prompt_with_tool_contract(prompt, config):
    if not config.get('_trust_tool_contract_reminder'):
        return prompt
    return ('Only use tools explicitly declared for this session. Some examples in the general manual '
            'are unavailable. If no calculation tool is declared, reason directly. When using a terminal, '
            'give searches or numerical scripts a short timeout and continue from observed results.\n\n' + prompt)


def target_config(name, seed, llm, runtime=None):
    """Native configuration only; never replace the upstream reasoning loop."""
    config = {'name': name, 'source_dir': str(seed), 'max_turns': 8, 'timeout': 600,
              'llm': dict(llm)}
    if name == 'miniagent':
        config['llm']['llm_max_retries'] = 1
    elif name == 'claude_code':
        config.update(tools=['Read', 'Glob', 'Grep', 'Skill'],
                      allowed_tools=['Read', 'Glob', 'Grep', 'Skill'])
        config['llm']['base_url'] = 'http://model-gateway'
    elif name in CHAT_HARNESSES:
        config.update(stream=False, request_timeout=180)
        config['llm'].update(stream=False, api_mode='chat_completions')
    if name == 'codex':
        config.pop('max_turns')
        config['llm'].pop('max_tokens',None)
    if name == 'pi':
        config['llm'].update(provider_name='deepseek', model_api='openai-completions')
    runtime = dict(runtime or {})
    cpu_seconds = runtime.pop('process_cpu_seconds', None)
    if cpu_seconds is not None:
        if name not in SNAPSHOT_HARNESSES or type(cpu_seconds) is not int or not 1 <= cpu_seconds <= 3600:
            raise ValueError('Explicit per-process CPU limit requires a supported snapshot container and 1..3600 seconds')
        config['_trust_process_cpu_seconds'] = cpu_seconds
    reminder = runtime.pop('tool_contract_reminder', False)
    if type(reminder) is not bool or (reminder and name not in TOOL_REMINDER_HARNESSES):
        raise ValueError('Tool contract reminder requires a supported native harness')
    if reminder:
        config['_trust_tool_contract_reminder'] = True
    scratch_shell=runtime.pop('scratch_shell',False)
    if type(scratch_shell) is not bool or (scratch_shell and name!='claude_code'):
        raise ValueError('The scratch shell option requires an isolated Claude Code target')
    if scratch_shell:
        for key in ('tools','allowed_tools'):
            config[key].append('Bash')
    container_sandbox=runtime.pop('container_sandbox',False)
    if type(container_sandbox) is not bool or container_sandbox and name!='codex':
        raise ValueError('container_sandbox is an explicit Codex Docker-runtime option')
    if container_sandbox:
        # The native Python backend only implements Seatbelt on macOS. In our
        # dedicated Docker runner the OS boundary is the existing non-root,
        # network-disabled container; no host workspace or credentials enter it.
        config['sandbox']='danger-full-access'
        config['_trust_container_sandbox']=True
    if 'reasoning_effort' in runtime:
        effort=runtime.pop('reasoning_effort')
        if name!='codex' or effort not in ('none','low','high','max'):
            raise ValueError('Explicit reasoning_effort requires Codex and an official supported effort')
        config['llm']['reasoning_effort']=effort
    if runtime.keys()-{'max_turns','timeout'}:
        raise ValueError('Target runtime accepts max_turns and timeout only')
    if name=='codex' and 'max_turns' in runtime:
        raise ValueError('Codex uses timeout and API budgets rather than max_turns')
    for key,value in runtime.items():
        if type(value) is not int or not 1<=value<=(128 if key=='max_turns' else 3600):
            raise ValueError('Invalid target runtime limit')
    config.update(runtime)
    return config
