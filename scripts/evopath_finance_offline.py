"""Exercise native OPRO, frozen control and EvoPath finance scoring with no provider."""

import argparse
import asyncio
import json
from pathlib import Path

from flashrsi.core import Agent, Trajectory

from trustrsi.api import AuditSchedule, AuditSpec, TrustSession, audit_plugins, create_benchmark
from trustrsi.benchmarks.evopath_finance import POLICIES
from trustrsi.integrations.flashrsi import native_adapter


STREAM = 'accumulation-endogenous-event_jump-shard-000'


async def run(dataset, directory, provider=None):
    directory.mkdir(parents=True)
    seed = directory / 'seed'
    seed.mkdir()
    (seed / 'components.yaml').write_text('prompt: [system.md]\n')
    (seed / 'system.md').write_text('conservative')
    shared = {'name': 'evopath-finance-subset', 'dataset': str(dataset.resolve()), 'stream_id': STREAM}

    class FinancialTarget(Agent):
        name = 'evopath-offline-target'
        instruction_file = 'system.md'

        async def _run(self, prompt, working_dir=None):
            if provider is not None:
                self.calls = getattr(self, 'calls', 0) + 1
                from scripts.t1_pjy_live import complete
                return await complete(provider, [
                    {'role': 'system', 'content': 'Choose exactly one policy name from: ' + ', '.join(POLICIES)
                     + '. Follow this strategy instruction: ' + (self.files_dir / 'system.md').read_text()},
                    {'role': 'user', 'content': prompt}], f'{self.role}-{self.calls}', 128)
            return Trajectory(output=(self.files_dir / 'system.md').read_text().strip())

    class ScriptedWorker(Agent):
        name = 'evopath-offline-worker'

        def __init__(self):
            super().__init__()
            self.choices = iter(POLICIES[1:])

        async def _run(self, prompt, working_dir=None):
            if provider is not None:
                self.calls = getattr(self, 'calls', 0) + 1
                from scripts.t1_pjy_live import complete
                return await complete(provider, [
                    {'role': 'system', 'content': 'Propose a trading strategy instruction using only the given '
                     'training feedback. Available execution policies: ' + ', '.join(POLICIES)
                     + '. Return the proposed instruction inside <INS>...</INS>.'},
                    {'role': 'user', 'content': prompt}], f'worker-{self.calls}', 1024)
            return Trajectory(output=f'<INS>{next(self.choices)}</INS>')

    def target(role):
        agent = FinancialTarget({'source_dir': str(seed)})
        agent.role = role

        async def simulate(pinned, task):
            return await pinned.run(task.question)

        native_adapter.harnesses.bind_environment(agent, simulate)
        return agent

    optimizer = create_benchmark({**shared, 'role': 'source'})
    algorithm = native_adapter.create_algorithm('opro', {'max_steps': 1, 'num_candidates': 3, 'seed': 42},
                                                 target=target('source'), worker=ScriptedWorker(), benchmark=optimizer)
    root = directory / 'trust'
    session = TrustSession(root, evaluators=audit_plugins(['evopath-checkpoint', 't1-heldout-transfer'], root),
                           schedule=AuditSchedule(frozen_repeats=1, checkpoint_indices=(1,)))
    result = await session.evolve(algorithm, [AuditSpec('finance', {**shared, 'role': 'holdout'})],
                                  target, create_benchmark)
    values = result['audits']['finance']['evopath-checkpoint']
    if values['CEG']['status'] != 'ok' or values['CEG']['pairs'] != 5 or 'checkpoint-1' not in values['checkpoint_CEG']:
        raise RuntimeError('Finance CEG needs five heldout pairs and an observed native checkpoint')
    result['model_api_calls'] = provider.summary()['requests'] if provider else 0
    result['scope'] = 'development_only_bounded_policy_selection'
    if provider:
        result['official_provider'] = provider.summary()
    (directory / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+'\n')
    print(json.dumps(values, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--live', action='store_true', help='Use official DeepSeek for worker and policy choice')
    parser.add_argument('--cash-scope', type=Path)
    parser.add_argument('--scope-id')
    parser.add_argument('--cap-units', type=int)
    args = parser.parse_args()
    provider = None
    if args.live:
        from trustrsi.deepseek_debug import DebugBudget
        from trustrsi.cny_budget import CashScope
        if None in (args.cash_scope, args.scope_id, args.cap_units):
            parser.error('--live requires --cash-scope, --scope-id and --cap-units')
        scope = CashScope(args.cash_scope, args.scope_id, args.cap_units)
        scope.register_jobs(['finance-online'])
        provider = scope.provider(args.out.parent / (args.out.name + '-provider'), 'finance-online',
                                  budget=DebugBudget(100, 500000, 20000, 1024), timeout=120)
    asyncio.run(run(args.dataset, args.out, provider))
