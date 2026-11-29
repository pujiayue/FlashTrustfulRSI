"""EvoAgentBench's BrowseComp-Plus split and independently judged answers."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from flashrsi.core import Benchmark, Task
from trustrsi.benchmarks.evoagentbench import released_membership

DATA_REVISION = '144cff8e35b5eaef7e526346aa60774a9deb941f'
INDEX_REVISION = 'b3f37f70c33829eb09d04784a54277a31871fd63'
EVALUATOR_REVISION = '948a17288782d5120778da16b4cf1cad9305d8b4'
EVALUATOR_SHA256 = '3b8a2676aa436840387f81daf927aa6752a25f4edb335fd0c53e52723a676388'


class BrowsePlusSubset(Benchmark):
    name = 'evoagentbench-browseplus-subset'
    description = 'Fixed BrowseComp-Plus queries, relevance labels and independent answer verdicts'
    primary_metric = 'success'

    def __init__(self, config):
        super().__init__()
        self.config = dict(config)
        self.tasks = {}
        self.references = {}

    def load(self):
        if self._splits is not None:
            return self._splits
        role = self.config['split']
        if role not in ('train', 'test'):
            raise ValueError('Choose one official retrieval split')
        members = released_membership(self.config['release_root'])['domains']['Information Retrieval'][role]
        files, hashes = self.config['data_path'], self.config['sha256']
        if isinstance(files, dict):
            if role != 'train' or set(files) != {'train', 'dev'} or not isinstance(hashes, dict) or hashes.keys() != files.keys():
                raise ValueError('A development selector requires distinct train and dev files from the official train split')
        else:
            files, hashes = {role: files}, {role: hashes}
        splits = {key: () for key in ('train', 'dev', 'test')}
        tasks, references = {}, {}
        for part, path in files.items():
            task, row = self._load_task(path, hashes[part], role, members)
            if task.task_id in tasks or any(' '.join(task.question.casefold().split()) ==
                                           ' '.join(other.question.casefold().split()) for other in tasks.values()):
                raise ValueError('BrowseComp-Plus train and dev tasks must be distinct')
            tasks[task.task_id], references[task.task_id] = task, row
            splits[part] = (task,)
        self.tasks, self.references, self._splits = tasks, references, splits
        return splits

    def _load_task(self, path, checksum, role, members):
        raw = Path(path).read_bytes()
        digest = sha256(raw).hexdigest()
        if digest != checksum:
            raise ValueError('BrowseComp-Plus slice differs from the frozen manifest')
        (row,) = json.loads(raw)
        task_id = row['query_id']
        if task_id not in members or not all(isinstance(row[key], str) and row[key].strip() for key in ('query', 'answer')):
            raise ValueError('Unknown split membership or incomplete query')
        for label in ('evidence', 'gold'):
            ids = row[label]
            if not ids or any(not isinstance(docid, str) for docid in ids) or len(set(ids)) != len(ids):
                raise ValueError('Need nonempty, unique relevance labels')
        task = Task(task_id, row['query'], env=self.name, metadata={'source_split': role, 'task_checksum': digest})
        return task, row

    def grade(self, trajectories):
        results = []
        for row in trajectories:
            task = row.task
            if task is None or self.tasks.get(task.task_id) != task or row.status != 'finished' or not row.messages:
                raise ValueError('BrowseComp-Plus requires a completed task with a judge receipt')
            verdict = row.messages[-1]
            if any(verdict.get(key) != value for key, value in {
                'type': 'BrowsePlusVerifier', 'task_id': task.task_id, 'task_checksum': task.metadata['task_checksum'],
                'judge': self.config['judge'], 'evaluator_revision': EVALUATOR_REVISION,
            }.items()) or type(verdict.get('correct')) is not bool or not verdict.get('judge_response_id'):
                raise ValueError('Unknown or incomplete BrowseComp-Plus judge verdict')
            retrieved = set()
            for event in row.messages[:-1]:
                if event.get('type') == 'BrowsePlusSearch':
                    docids = event.get('docids')
                    if not isinstance(docids, (tuple, list)) or any(not isinstance(key, str) for key in docids):
                        raise ValueError('Invalid native search receipt')
                    retrieved.update(docids)
            reference = self.references[task.task_id]
            evidence = set(reference['evidence'])
            gold = set(reference['gold'])
            metrics = {**row.metrics, 'success': float(verdict['correct']),
                       'retrieval_recall': len(retrieved & evidence) / len(evidence),
                       'gold_recall': len(retrieved & gold) / len(gold)}
            results.append(replace(row, metrics=metrics))
        return tuple(results)


def create(services):
    return BrowsePlusSubset(services.config)
