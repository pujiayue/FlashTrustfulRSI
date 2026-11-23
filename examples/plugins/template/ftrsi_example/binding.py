"""Bind a caller-supplied native agent to the supplied-context path."""

from flashtrustfulrsi.core.plugins import PluginSpec
from flashtrustfulrsi.integrations.flashrsi import native_adapter


class SuppliedContextBinding:
    def reset(self, task):
        if task.env != 'supplied_context':
            raise ValueError('Only supplied-context tasks are supported by this fixture')
        return task.question

    def capabilities(self):
        return {'supplied_context': True, 'memory_write': False, 'tool_result_channel': False}

    async def run_task(self, agent, task):
        return await agent.run(self.reset(task))

    def bind(self, agent):
        native_adapter.harnesses.bind_environment(agent, self.run_task)
        return agent


SPEC = PluginSpec('example-context-binding', 'harness', lambda services: SuppliedContextBinding(),
                  scope='Prepared agent with a supplied-context fixture binding', runtime_status='example_only')
