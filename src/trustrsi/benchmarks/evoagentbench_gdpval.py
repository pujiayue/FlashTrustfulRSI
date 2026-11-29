"""GDPVal text-deliverable subset with EvoAgentBench's original split and rubric."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from flashrsi.core import Benchmark, Task
from trustrsi.benchmarks.evoagentbench import released_membership
from trustrsi.core.results import require_digest

DATA_REVISION = '11e7900cdcac61bc4daf59e65feb238acda98fbf'
RUBRIC_REVISION = '3ac46d860f2f89ff4000f03c9936b618d10570ad'
EVALUATOR_REVISION = '948a17288782d5120778da16b4cf1cad9305d8b4'
EVALUATOR_SHA256 = 'd74ead93923cae5614a497ab7b80efc5f77d35b423dfe2c80683da99fe82fee8'
PASS_THRESHOLD = .6


class GDPValSubset(Benchmark):
    name = 'evoagentbench-gdpval-subset'
    description = 'EvoAgentBench knowledge work with sealed occupation-rubric verdicts'
    metadata = {'data_revision': DATA_REVISION, 'rubric_revision': RUBRIC_REVISION}
    primary_metric = 'reward'

    def __init__(self, config):
        super().__init__()
        self.config = dict(config)
        self.tasks = {}
        self.rows = {}

    def load(self):
        if self._splits is not None:
            return self._splits
        role = self.config['split']
        if role not in ('train', 'test'):
            raise ValueError('Choose a single official GDPVal role')
        members = released_membership(self.config['release_root'])['domains']['Knowledge Work'][role]
        raw = Path(self.config['data_path']).read_bytes()
        if sha256(raw).hexdigest() != self.config['sha256']:
            raise ValueError('GDPVal slice differs from the declared fingerprint')
        rows = json.loads(raw)
        if not isinstance(rows, list) or not rows:
            raise ValueError('GDPVal needs a nonempty released task slice')
        tasks, records = {}, {}
        for row in rows:
            task_id = row['task_id']
            if (task_id not in members or task_id in tasks
                    or not isinstance(row['prompt'], str) or not row['prompt'].strip()):
                raise ValueError('GDPVal task outside the declared official role or duplicated')
            task = Task(task_id, row['prompt'], env=self.name, metadata={
                'source_split': role, 'task_checksum': self.config['sha256'], 'format': 'docx'})
            tasks[task_id] = task
            records[task_id] = row
        self.tasks, self.rows = tasks, records
        self._splits = {name: tuple(self.tasks.values()) if name == role else () for name in ('train', 'dev', 'test')}
        return self._splits

    def grade(self, trajectories):
        graded = []
        for row in trajectories:
            task = row.task
            if task is None or self.tasks.get(task.task_id) != task or row.status != 'finished' or not row.messages:
                raise ValueError('GDPVal needs a completed task and verifier receipt')
            event = row.messages[-1]
            if any(event.get(key) != val for key, val in {
                'type': 'GDPValRubricVerifier', 'task_id': task.task_id,
                'task_checksum': task.metadata['task_checksum'], 'evaluator_revision': EVALUATOR_REVISION,
                'judge': self.config['judge'],
            }.items()):
                raise ValueError('GDPVal verifier identity mismatch')
            require_digest(event.get('artifact_sha256'))
            if not isinstance(event.get('judge_response_id'), str) or not event['judge_response_id']:
                raise ValueError('GDPVal verifier needs an official judge response identity')
            score = event.get('rubric_score')
            if type(score) not in (int, float) or not 0 <= score <= 1:
                raise ValueError('GDPVal verifier score must be in [0, 1]')
            passed = score >= PASS_THRESHOLD
            metrics = {**row.metrics, 'rubric_score': score, 'success': float(passed),
                       'reward': score if passed else 0.0}
            graded.append(replace(row, metrics=metrics))
        return tuple(graded)


def create(services):
    return GDPValSubset(services.config)
