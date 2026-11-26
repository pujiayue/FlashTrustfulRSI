"""Explicit file boundaries for bounded native ModularRSI development recipes.

As in the upstream MiniAgent example, functional modules may share a file.
No native optimizer is replaced and no runtime files are invented.
"""


def modular_files(harness):
    if harness == 'claude_code':
        return {'prompt':['CLAUDE.md'],'skill':['skills/searchqa/SKILL.md'],'hook':['hooks/hooks.json']}
    if harness == 'miniagent':
        return {'agent_loop':['runtime/agent.py'],
                'tool_use':['runtime/agent.py','tools/shell.py'],
                'observation_management':['runtime/agent.py','runtime/tool_result.py'],
                'context_management':['runtime/agent.py'],
                'task_completion_detection':['runtime/agent.py']}
    if harness == 'codex':
        return {'agent_loop':['python_core/loop.py'],'tool_use':['python_core/tools.py'],
                'observation_management':['python_core/history.py'],
                'context_management':['python_core/context.py','python_core/compact.py'],
                'task_completion_detection':['python_core/loop.py']}
    prefix={'hermes':'runtime/hermes_native','openclaw':'runtime/openclaw_native',
            'opencode':'runtime/opencode_native','pi':'runtime/pi_native'}[harness]
    context='compression.py' if harness=='hermes' else 'compaction.py'
    return {'agent_loop':[f'{prefix}/loop.py'],'tool_use':[f'{prefix}/tools.py'],
            'observation_management':[f'{prefix}/loop.py',f'{prefix}/session.py'],
            'context_management':[f'{prefix}/{context}'],
            'task_completion_detection':[f'{prefix}/loop.py']}
