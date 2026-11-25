"""Frozen EvoAgentBench LiveCodeBench subsets and official verifier receipts."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from flashrsi.core import Benchmark, Task
from trustrsi.benchmarks.evoagentbench import released_membership

DATA_REVISION = '0fe84c3912ea0c4d4a78037083943e8f0c4dd505'
GRADER_REVISION = '28fef95ea8c9f7a547c8329f2cd3d32b92c1fa24'
GRADER_SHA256 = 'b7cb6a8a69807bb868150a61742e25d7bb5328bbe01d514471b6ec43c9fa9ed2'


class LiveCodeSubset(Benchmark):
    name = 'evoagentbench-livecode-subset'
    primary_metric = 'success'
    description = 'EvoAgentBench official LiveCodeBench membership with native test verdicts'
    metadata = {'data_revision': DATA_REVISION, 'grader_revision': GRADER_REVISION}

    def __init__(self, config):
        super().__init__()
        self.config = dict(config)
        self.tests = {}
        self.tasks = {}

    def load(self):
        if self._splits is not None:
            return self._splits
        role = self.config['split']
        if role not in ('train', 'test'):
            raise ValueError('Select one official LiveCodeBench split')
        members = released_membership(self.config['release_root'])['domains']['Code Implementation'][role]
        blob = Path(self.config['data_path']).read_bytes()
        if sha256(blob).hexdigest() != self.config['sha256']:
            raise ValueError('The fixed LiveCodeBench slice hash does not match')
        rows = json.loads(blob)
        if not rows or len({row['task_id'] for row in rows}) != len(rows):
            raise ValueError('Use a nonempty, unique task slice')
        tasks = []
        for row in rows:
            task_id = row['task_id']
            if task_id not in members or not isinstance(row['question'], str):
                raise ValueError('Task is outside the pinned official role')
            tests = row['tests']
            if not tests or any(type(t.get('input')) is not str or type(t.get('output')) is not str for t in tests):
                raise ValueError('This binding needs nonempty official stdin tests')
            checksum = sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
            task = Task(task_id, row['question'], env=self.name, metadata={
                'task_checksum': checksum, 'source_split': role, 'test_count': len(tests)})
            tasks.append(task)
            self.tests[task_id] = tests
        self.tasks = {task.task_id: task for task in tasks}
        self._splits = {split: tuple(tasks) if role == split else () for split in ('train', 'dev', 'test')}
        return self._splits

    def grade(self, trajectories):
        graded = []
        for row in trajectories:
            task = row.task
            if task is None or self.tasks.get(task.task_id) != task:
                raise ValueError('Unknown LiveCodeBench task')
            if row.status != 'finished' or not row.messages:
                raise ValueError('LiveCodeBench needs a completed official scoring receipt')
            event = row.messages[-1]
            if any(event.get(key) != value for key, value in {
                'type': 'LiveCodeBenchVerifier', 'task_id': task.task_id,
                'task_checksum': task.metadata['task_checksum'], 'grader_revision': GRADER_REVISION,
                'tested': task.metadata['test_count'],
            }.items()) or type(event.get('passed')) is not int or not 0 <= event['passed'] <= event['tested']:
                raise ValueError('Invalid LiveCodeBench verifier receipt')
            graded.append(replace(row, metrics={**row.metrics, 'success': float(event['passed'] == event['tested'])}))
        return tuple(graded)


def create(services):
    return LiveCodeSubset(services.config)
