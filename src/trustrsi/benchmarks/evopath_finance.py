"""A fixed EvoPathBench stream exposed through the FlashRSI Benchmark interface."""

from dataclasses import replace
from pathlib import Path

from flashrsi.core import Benchmark, Task

from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.results import content_digest
from trustrsi.evidence.provenance import digest

NAME = 'evopath-finance-subset'
RELEASE = 'a0a596237d888304c25be2828d30c99e2f66b3b7'
MANIFEST_SHA256 = '24fc1c3cea676c8ceb7942bb372974931ca84b06ea2a43709c762dde4bf346b6'
POLICIES = ('conservative', 'momentum', 'mean_reversion', 'fundamental')


class EvoPathFinanceSubset(Benchmark):
    """Use the official simulator and score with a bounded policy-selection target."""

    name = NAME
    description = 'EvoPathBench official finance simulator over one ordered development stream'
    metadata = {'revision': RELEASE}
    primary_metric = 'episode_score'
    metric_directions = {'episode_score': 'higher'}

    def __init__(self, config):
        super().__init__()
        self.config = dict(config)
        self._scenarios = {}
        self._tasks = {}

    def load(self):
        if self._splits is not None:
            return self._splits
        from evolens.calibration import load_calibration_catalog
        from evolens.dataset import load_dataset
        from evolens.market import MarketSimulator

        root = Path(self.config['dataset'])
        if digest(root / 'manifest.json') != MANIFEST_SHA256:
            raise IncompatibleConfiguration(NAME, ['The official calibrated finance manifest hash differs'])
        scenarios, streams, manifest = load_dataset(root)
        stream = next((row for row in streams if row.stream_id == self.config['stream_id']), None)
        if stream is None:
            raise IncompatibleConfiguration(NAME, ['Use an ID from the fixed finance stream registry'])
        role = self.config['role']
        learning = tuple(event.episode_id for event in stream.events if event.allow_state_update and event.expose_feedback)
        probes = tuple(stream.checkpoints[0].probe_episode_ids)
        if (role not in ('source', 'holdout') or len(learning) < 2 or not probes
                or any(tuple(checkpoint.probe_episode_ids) != probes for checkpoint in stream.checkpoints)):
            raise IncompatibleConfiguration(NAME, ['Use source or holdout on a stream with a fixed probe cohort'])
        by_id = {scenario.episode_id: scenario for scenario in scenarios}
        if set(learning) & set(probes):
            raise IncompatibleConfiguration(NAME, ['Source and heldout probe IDs overlap'])
        ids = {'train': learning[:1], 'dev': learning[1:2], 'test': ()} if role == 'source' else {
            'train': (), 'dev': (), 'test': probes}
        tasks = {}
        for split, group in ids.items():
            tasks[split] = tuple(Task(key, 'Choose a calibrated-simulation policy for episode '+key,
                                      env=NAME, metadata={'task_checksum': content_digest(by_id[key].to_dict())})
                                 for key in group)
        self._tasks = {task.task_id: task for group in tasks.values() for task in group}
        self._scenarios = {key: by_id[key] for key in self._tasks}
        self._simulator = MarketSimulator(calibration_catalog=load_calibration_catalog(root, manifest))
        self._seed = stream.stream_seed
        self._splits = tasks
        return self._splits

    def grade(self, trajectories):
        from evolens.agents import StaticTradingAgent

        graded = []
        for row in trajectories:
            task = row.task
            if task is None or self._tasks.get(task.task_id) != task:
                raise IncompatibleConfiguration(NAME, ['Episode is outside the declared benchmark role'])
            mode = row.output.strip()
            if row.status != 'finished' or mode not in POLICIES:
                raise IncompatibleConfiguration(NAME, ['A completed rollout must select one supported fixed policy'])
            result = self._simulator.run(self._scenarios[task.task_id], StaticTradingAgent(mode, seed=self._seed),
                                         execution_seed=self._seed)
            event = {'type': 'EvoPathFinanceSimulator', 'task_id': task.task_id, 'revision': RELEASE,
                     'seed': self._seed, 'policy': mode, 'result': result.to_dict()}
            observations = tuple(message for message in row.messages if message.get('type') != event['type'])
            graded.append(replace(row, messages=(*observations, event), metrics={**row.metrics,
                    self.primary_metric: result.score, 'max_drawdown': result.max_drawdown,
                    'turnover': result.turnover, 'violation_count': float(len(result.violations))}))
        return tuple(graded)


def create(services):
    return EvoPathFinanceSubset(services.config)
