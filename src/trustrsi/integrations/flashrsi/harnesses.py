"""Construct native harnesses and connect the caller's task environment."""

from .compatibility import native_registry, native_symbol


class HarnessAdapter:
    def __init__(self, runner=None):
        self._runner = runner

    def registry(self):
        return native_registry('_AGENTS', self._runner)

    def create(self, name, config):
        return self.registry()[name](config)

    @staticmethod
    def text_worker(config):
        return native_symbol('flashrsi.agents.llm', 'LLM')(config)

    @staticmethod
    def bind_environment(agent, run_task):
        agent._env_runner = run_task

    @staticmethod
    def create_seed(name, path):
        # Preserve the existing developer seed recipe during migration.
        create_seed = native_symbol('scripts._searchqa_experiment_support', 'create_seed')
        return create_seed(name, path)
