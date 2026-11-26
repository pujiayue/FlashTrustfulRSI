"""Construct native harnesses and connect the caller's task environment."""

from trustrsi.core.applicability import IncompatibleConfiguration

from .compatibility import native_registry, native_symbol


class HarnessAdapter:
    def __init__(self, runner=None):
        self._runner = runner

    def registry(self):
        return native_registry('_AGENTS', self._runner)

    def create(self, name, config):
        registry = self.registry()
        if name not in registry:
            raise IncompatibleConfiguration(name, ['Unknown native FlashRSI harness'])
        return registry[name](config)

    @staticmethod
    def text_worker(config):
        return native_symbol('flashrsi.agents.llm', 'LLM')(config)

    @staticmethod
    def bind_environment(agent, run_task):
        agent._env_runner = run_task

    @staticmethod
    def require_environment(target, tasks):
        """Require native bindings while allowing explicit caller-owned rollout overrides."""
        if getattr(target, '_env_runner', False) is not None:
            return
        environments = sorted({task.env for task in tasks if task.env is not None})
        if environments and type(target).rollout is native_symbol('flashrsi.core.agent', 'Agent').rollout:
            raise IncompatibleConfiguration('harness', ['Bind an execution environment for ' + ', '.join(environments)])

    @staticmethod
    def create_seed(name, path):
        # Preserve the existing developer seed recipe during migration.
        create_seed = native_symbol('scripts._searchqa_experiment_support', 'create_seed')
        return create_seed(name, path)
