"""Resolve explicit task runtimes separately from native harnesses and benchmarks."""
from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.plugins import Services
from trustrsi.core.registry import create_plugin


class PreparedEnvironments:
    def __init__(self, configs, pools, directory, *, native_benchmarks=()):
        self.bindings = {}
        self.receipts = []
        for config in configs:
            services = Services(directory, config=config, native_benchmarks=tuple(native_benchmarks))
            binding = create_plugin(config['name'], 'environment', services)
            environments = tuple(binding.task_environments)
            if (not environments or len(set(environments)) != len(environments)
                    or any(not isinstance(name, str) or not name for name in environments)
                    or 'supplied_context' in environments or self.bindings.keys() & set(environments)):
                raise ValueError('Task runtimes must declare distinct non-context environments')
            tasks = tuple(task for pool in pools.values() for task in pool if task.env in environments)
            if not tasks:
                raise ValueError('Configured task runtime has no matching tasks')
            receipt = binding.prepare(tasks)
            self.receipts.append({'plugin': config['name'], 'environments': environments, 'preflight': receipt})
            self.bindings.update({name: binding for name in environments})

    @property
    def uses_host_judge(self):
        return any(getattr(binding, 'requires_host_judge', False) for binding in self.bindings.values())

    async def run(self, agent, task, *, host_judge=None):
        if task.env == 'supplied_context':
            return await agent.run(task.question)
        binding = self.bindings.get(task.env)
        if binding is None:
            raise IncompatibleConfiguration('environment', ['No prepared task runtime: '+str(task.env)])
        if getattr(binding, 'requires_host_judge', False):
            if host_judge is None:
                raise ValueError('Task runtime requires an isolated host judge ledger')
            return await binding.run(agent, task, host_judge=host_judge)
        return await binding.run(agent, task)
