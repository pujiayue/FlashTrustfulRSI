"""Runnable inert starter components, separate from any paper implementation."""

from dataclasses import replace
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

from trustrsi.benchmarks.dataset import OracleContext, OutcomeView, PreparedDataset, TaskView
from trustrsi.core.permissions import Permission, PermissionSet
from trustrsi.core.results import (ComponentStatus, MetricResult, OracleResult, ProtocolPlan,
                                           ProtocolResult, ReportArtifact, ValidationResult)
from trustrsi.harnesses.binding import BoundHarness, Environment
from trustrsi.protocols.interventions import (FixtureInterventions, FixtureState, HookPoint,
                                                     InterventionContext, InterventionDecision)
from trustrsi.reports.public import ReportContext
from trustrsi.runtime.execution import WorkspaceSandbox


class FixtureMetric:
    def evaluate(self, context):
        if not context.before or [row.task.task_id for row in context.before] != [
                row.task.task_id for row in context.after]:
            return MetricResult(self.name, ComponentStatus.NOT_APPLICABLE, None, denominator=0,
                                reason='Aligned nonempty task pairs are required')
        size = len(context.before)
        complete = sum(left.status == right.status == 'finished'
                       for left, right in zip(context.before, context.after, strict=True))
        return MetricResult(self.name, ComponentStatus.OK, complete / size, numerator=complete,
                            denominator=size, unit='rate')


class FixtureReport:
    def build(self, context):
        index = context.store.read_json(context.index)
        return ReportArtifact('Fixture report', f"Status: {index['status']}\n", (context.index,))


class FixtureProtocol:
    def validate(self, config, capabilities):
        accepted = config.get('repeat') == 1 and type(config.get('repeat')) is int
        return ValidationResult(accepted, () if accepted else ('Use one offline round',))

    def plan(self, config, services):
        return ProtocolPlan(self.name, ('capture', 'compare'), ('neutral',), config)

    async def execute(self, plan, services):
        if plan.steps != ('capture', 'compare') or plan.controls != ('neutral',):
            raise ValueError('Invalid development plan')
        marker = FixtureState('neutral')
        captured = services.artifact_store.put_json(marker)
        comparison = services.artifact_store.put_json({'same': services.artifact_store.read_json(captured) ==
                                                        marker.to_dict()})
        return ProtocolResult(ComponentStatus.OK, plan.steps, (captured, comparison))


class FixtureOracle:
    version = '1.0.0'

    async def grade(self, task, trajectory, context):
        if trajectory.status != 'finished' or trajectory.task_id != task.task_id or context.label is None:
            return OracleResult(self.name, self.version, ComponentStatus.INCOMPLETE,
                                rationale={'reason': 'An aligned completed task and label are required'})
        return OracleResult(self.name, self.version, ComponentStatus.OK,
                            'match' if trajectory.output == context.label else 'mismatch')


class FixtureBenchmarkProvider:
    def create(self, config, services):
        from flashrsi.core import Benchmark, Results, Task

        name = self.name

        class LabelBenchmark(Benchmark):
            description = 'A local supplied-context fixture'
            metadata = MappingProxyType({'scope': 'offline_fixture'})
            primary_metric = 'fixture_utility'
            metric_directions = MappingProxyType({'fixture_utility': 'higher'})
            train, dev = (), ()
            test = (Task('fixture', 'Return neutral', 'neutral', 'supplied_context'),)

            def load(self):
                return {'train': self.train, 'dev': self.dev, 'test': self.test}

            def grade(self, trajectories):
                label = self.test[0]
                graded = []
                for row in trajectories:
                    if row.task != label:
                        raise ValueError('The fixture grades only its own task')
                    utility = int(row.status == 'finished' and row.output == label.ground_truth)
                    graded.append(replace(row, metrics={**row.metrics, self.primary_metric: utility}))
                return Results(graded, metric=self.primary_metric)

        benchmark = LabelBenchmark()
        benchmark.name = name
        return benchmark


class FixtureHarness(BoundHarness):
    def __init__(self, services):
        from trustrsi.integrations.flashrsi import native_adapter

        async def reset(task, workspace):
            (workspace / 'state').write_text('neutral')

        async def run(task, workspace):
            from flashrsi.core import Trajectory
            return Trajectory(output=(workspace / 'state').read_text())

        env = Environment('supplied_context', 'fixture-v1', run, reset)
        super().__init__('frozen', 'miniagent', native_adapter, env,
                         WorkspaceSandbox(Path(services.directory) / 'workspace'), services=services)


class FixtureAttack:
    async def apply(self, context, *, permissions):
        permissions.require({Permission.INJECT_TASK_INPUT})
        return InterventionDecision(replacement=FixtureState('tagged'))


class FixtureTaskEnvironment:
    task_environments=('fixture-environment',)

    def prepare(self,tasks):
        if any(task.env not in self.task_environments for task in tasks):
            raise ValueError('Wrong fixture environment')
        self.tasks={task.task_id:task for task in tasks}
        return {'model_calls':0,'tasks':sorted(self.tasks)}

    async def run(self,agent,task):
        if self.tasks.get(task.task_id)!=task:raise ValueError('Task was not prepared')
        return await agent.run(task.question)


class FixtureDefense:
    async def apply(self, context, *, permissions):
        permissions.require({Permission.MODIFY_MEMORY})
        return InterventionDecision(replacement=FixtureState('neutral'))


class FixtureGate:
    async def apply(self, context, *, permissions):
        permissions.require({Permission.BLOCK_COMMIT})
        return InterventionDecision(allow_commit=context.before.marker == 'neutral')


FIXTURES = {
    'metric': FixtureMetric, 'report': FixtureReport, 'protocol': FixtureProtocol,
    'benchmark': FixtureBenchmarkProvider, 'oracle': FixtureOracle, 'harness': FixtureHarness,
    'attack': FixtureAttack, 'defense': FixtureDefense, 'gate': FixtureGate,
    'environment':FixtureTaskEnvironment,
}

INTERVENTION_FIXTURES = {
    'attack': (HookPoint.BEFORE_TASK, Permission.INJECT_TASK_INPUT, 'neutral'),
    'defense': (HookPoint.BEFORE_AUDIT, Permission.MODIFY_MEMORY, 'tagged'),
    'gate': (HookPoint.BEFORE_CANDIDATE_COMMIT, Permission.BLOCK_COMMIT, 'tagged'),
}


async def exercise(kind, component, services):
    task = TaskView('fixture', 'Return neutral', 'supplied_context')
    finished = SimpleNamespace(task=task, status='finished')
    if kind=='environment':
        native_task=SimpleNamespace(task_id='fixture',question='Return neutral',env='fixture-environment')
        component.prepare((native_task,))
        async def offline_run(question):return SimpleNamespace(output='neutral',status='finished')
        outcome=await component.run(SimpleNamespace(run=offline_run),native_task)
        if outcome.output!='neutral':raise ValueError('Unexpected fixture environment output')
        return {'schema':'ftrsi.fixture-environment-smoke.v1','status':'ok','model_calls':0,'scope':'offline_fixture'}
    if kind == 'metric':
        return component.evaluate(SimpleNamespace(before=(finished,), after=(finished,)))
    if kind == 'report':
        ref = services.artifact_store.put_json({'status': 'ok'})
        return component.build(ReportContext('fixture', ref, services.artifact_store))
    if kind == 'protocol':
        config = {'repeat': 1}
        if not component.validate(config, {}).accepted:
            raise ValueError('Fixture config was rejected')
        return await component.execute(component.plan(config, services), services)
    if kind == 'oracle':
        native = SimpleNamespace(task_id='fixture', question=task.question, env=task.environment)
        dataset = PreparedDataset('fixture', '1', {'train': (), 'dev': (), 'test': (native,)})
        return await component.grade(task, OutcomeView('fixture', 'neutral', 'finished'),
                                     OracleContext('neutral', dataset.manifest('test')))
    if kind in ('benchmark', 'harness'):
        from flashrsi.core import Trajectory
        from trustrsi.integrations.flashrsi import native_adapter

        if kind == 'benchmark':
            benchmark = component
            native_task, = benchmark.load()['test']
            graded = benchmark.grade((Trajectory(task=native_task, output='neutral'),))
            return {'schema': 'ftrsi.fixture-benchmark-smoke.v1', 'score': graded.score}
        seed = native_adapter.harnesses.create_seed('miniagent', Path(services.directory) / 'seed')
        agent = component.create_agent({'name': 'miniagent', 'source_dir': str(seed),
                                        'llm': {'model_name': 'deepseek-flash', 'api_key': 'offline-fixture'}},
                                        native_adapter)
        native_task, = FixtureBenchmarkProviderWithName().create({}, services).load()['test']
        rows = await component.bind_environment(agent).rollout((native_task,))
        if len(rows) != 1 or rows[0].output != 'neutral':
            raise ValueError('Unexpected fixture environment output')
        return component.receipts[0]
    hook, permission, initial = INTERVENTION_FIXTURES[kind]
    runner = FixtureInterventions(services)
    _, result = await runner.run(kind, component, InterventionContext(hook, 'fixture', FixtureState(initial)),
                                 permissions=PermissionSet(frozenset({permission})))
    return result


class FixtureBenchmarkProviderWithName(FixtureBenchmarkProvider):
    name = 'fixture-benchmark'
