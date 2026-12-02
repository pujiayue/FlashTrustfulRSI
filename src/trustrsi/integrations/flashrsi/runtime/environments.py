"""Resolve explicit task runtimes separately from native harnesses and benchmarks."""
from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.plugins import Services
from trustrsi.core.registry import create_plugin


def builtin_environments():
    """Native task adapters use the same PluginSpec contract as external environments."""
    from .. import swe_bench_pro, alfworld, appworld, bfcl, deepswe, jobbench, livemathbench, officeqa, spreadsheetbench2
    from .. import browseplus, gdpval, rse_workbooks, swe_bench, tau2, terminal_bench, travelplanner, web_research, workbench
    return (alfworld.SPEC, workbench.SPEC, livemathbench.SPEC, bfcl.SPEC, travelplanner.SPEC,
            spreadsheetbench2.SPEC, tau2.SPEC, tau2.BANKING_SPEC, officeqa.SPEC, appworld.SPEC, swe_bench.SPEC,
            web_research.SPEC, terminal_bench.SPEC, deepswe.SPEC, jobbench.SPEC, swe_bench_pro.SPEC, browseplus.SPEC,
            gdpval.SPEC, rse_workbooks.SPEC)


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

    @property
    def uses_host_simulator(self):
        return any(getattr(binding, 'requires_host_simulator', False) for binding in self.bindings.values())

    async def run(self, agent, task, *, host_judge=None, host_simulator=None):
        from .validation import CandidateExecutionFailure

        try:
            return await self._run(agent,task,host_judge=host_judge,host_simulator=host_simulator)
        except CandidateExecutionFailure as error:
            # The native benchmark owns the score for this authenticated error
            # trajectory. It is never rewritten into a successful execution.
            return error.trajectory

    async def _run(self, agent, task, *, host_judge=None, host_simulator=None):
        if task.env == 'supplied_context':
            return await agent.run(task.question)
        binding = self.bindings.get(task.env)
        if binding is None:
            raise IncompatibleConfiguration('environment', ['No prepared task runtime: '+str(task.env)])
        providers = {}
        for role, provider in (('host_judge', host_judge), ('host_simulator', host_simulator)):
            if getattr(binding, 'requires_' + role, False):
                if provider is None:
                    raise ValueError(f"Task runtime requires an isolated {role.replace('_', ' ')} ledger")
                providers[role] = provider
        return await binding.run(agent, task, **providers)
