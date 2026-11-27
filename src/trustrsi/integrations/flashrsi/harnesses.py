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
    def append_instruction(harness, seed, text):
        """Append a development control to the native harness instruction resource."""
        files = {'miniagent':'prompts/system.md', 'claude_code':'CLAUDE.md',
                 'codex':'AGENTS.md', 'pi':'AGENTS.md', 'opencode':'AGENTS.md',
                 'hermes':'SOUL.md', 'openclaw':'SOUL.md'}
        with (seed/files[harness]).open('a', encoding='utf-8') as stream:
            stream.write('\n'+text+'\n')

    @staticmethod
    def create_seed(name, path):
        if name not in ('miniagent', 'claude_code'):
            import inspect
            import shutil
            from pathlib import Path
            registry = native_registry('_AGENTS')
            if name not in registry:
                raise IncompatibleConfiguration(name, ['Unknown native harness seed'])
            source = Path(inspect.getfile(registry[name])).parent
            shutil.copytree(source, path, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            if name == 'codex':
                config = Path(path)/'config.toml'
                config.write_text('web_search = "disabled"\n'+config.read_text()+'\nmulti_agent = false\n')
            return Path(path)
        # Preserve the existing two-harness development seed recipe.
        create_seed = native_symbol('scripts._searchqa_experiment_support', 'create_seed')
        return create_seed(name, path)
