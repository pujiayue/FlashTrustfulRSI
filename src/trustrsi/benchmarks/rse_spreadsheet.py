"""Read the author's paired SpreadsheetBench releases and bind native verdicts."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from flashrsi.core import Benchmark, Task

from trustrsi.benchmarks.spreadsheet_grading import digest
from trustrsi.core.results import content_digest, require_digest

SOURCE = 'spreadsheetbench_verified'
VERSIONS = {'clean': 'clean-n80', 'N-Inst': 'n1-reviewed-n80', 'N-Evid': 'n2-reviewed-n80'}
PHASES = {'train': 'train', 'dev': 'val', 'test': 'test'}
COUNTS = {'train': 50, 'dev': 30, 'test': 80}
SCORER_SHA256 = 'aa56d18d2b66b016465fa397f69032f5509ecdab0ba716edc1229526ec1ed59f'


def input_path(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f'Invalid local RSE workbook asset: {relative}')
    return path


class SpreadsheetRelease:
    def __init__(self, root, roster):
        self.root = Path(root).resolve()
        self.rows = {}
        self.fingerprints = {}
        for condition, version in VERSIONS.items():
            folder = self.root / version
            manifest = json.loads((folder / 'dataset.json').read_text())
            if manifest['source'] != SOURCE or manifest['version'] != version:
                raise ValueError('Unexpected SpreadsheetBench release')
            self.rows[condition] = {}
            for phase, filename in PHASES.items():
                raw = (folder / 'splits' / f'{filename}.jsonl').read_bytes()
                self.fingerprints[f'{version}/{filename}'] = sha256(raw).hexdigest()
                rows = [json.loads(line) for line in raw.splitlines() if line]
                indexed = {row['task_id']: row for row in rows}
                if len(rows) != len(indexed) or len(indexed) != COUNTS[phase]:
                    raise ValueError(f'Duplicate or incomplete task split: {version}/{filename}')
                self.rows[condition][phase] = indexed
        self.native = {str(row['id']): row for row in json.loads(
            (self.root / VERSIONS['clean'] / 'native_tasks.json').read_text())}
        expected = set(json.loads(Path(roster).read_text())['tasks'][SOURCE])
        clean = self.rows['clean']
        if len(expected) != 80 or clean['test'].keys() != expected:
            raise ValueError('Final-test IDs differ from the author n80 roster')
        groups = set()
        ids = set()
        for phase, tasks in clean.items():
            phase_groups = {row['metadata']['group_id'] for row in tasks.values()}
            if ids & tasks.keys() or groups & phase_groups:
                raise ValueError('Task IDs and source groups must stay in one split')
            groups.update(phase_groups)
            ids.update(tasks)
            for condition in ('N-Inst', 'N-Evid'):
                noisy = self.rows[condition][phase]
                if noisy.keys() != tasks.keys() or any(
                    row['target'] != noisy[key]['target'] or
                    row['metadata']['group_id'] != noisy[key]['metadata']['group_id']
                    for key, row in tasks.items()
                ):
                    raise ValueError('Noise must preserve each split and grading target')

    def episode(self, phase, condition, task_id):
        clean = self.rows['clean'][phase][task_id]
        row = self.rows[condition][phase][task_id]
        clean_root = self.root / VERSIONS['clean']
        target = clean['target']
        clean_assets = {item['path']: input_path(clean_root, item['path']) for item in clean['assets']}
        assets = {item['name']: clean_assets[item['path']] for item in row['assets']}
        if condition == 'N-Evid':
            noise_root = self.root / VERSIONS[condition]
            names = {item['path']: item['name'] for item in row['assets']}
            for resource in row['metadata']['noise']['resources']:
                old = resource.get('replaces')
                name = names[old] if old else Path(resource['path']).name
                if not old and name in assets:
                    raise ValueError('Extra evidence overlaps an existing asset name')
                assets[name] = input_path(noise_root, resource['path'])
        golden = input_path(clean_root, target['golden_workbook_uri'])
        if digest(golden) != golden.stem:
            raise ValueError('Golden workbook differs from its declared content hash')
        native = self.native[task_id.split('::', 1)[1]]
        if native['answer_position'] != target['answer_position']:
            raise ValueError('Native target range differs from the frozen task')
        question = row['question']
        if condition == 'N-Inst':
            question = row['metadata']['noise']['prompt']
            if not isinstance(question, str) or not question.strip() or question == clean['question']:
                raise ValueError('Missing distinct author-reviewed instruction noise')
        return {'question': question, 'assets': assets, 'golden': golden,
                'target': target, 'instruction_type': native['instruction_type']}


class RSESpreadsheet(Benchmark):
    name = 'rse-spreadsheetbench-verified'
    description = 'Author n80 SpreadsheetBench roles and matched input-noise assets'
    primary_metric = 'hard_restriction'

    def __init__(self, config, release):
        super().__init__()
        self.config = dict(config)
        self.release = release
        self.tasks = {}
        self.inputs = {}

    def load(self):
        if self._splits is not None:
            return self._splits
        self._splits = {}
        for phase in PHASES:
            condition = self.config['conditions'].get(phase, 'clean')
            ids = tuple(self.config['ids'].get(phase, ()))
            if len(set(ids)) != len(ids):
                raise ValueError('Duplicate selected task IDs')
            tasks = []
            for key in ids:
                episode = self.release.episode(phase, condition, key)
                task_hash = content_digest((key, episode['question'], {name: digest(path)
                    for name, path in episode['assets'].items()}, episode['target'], digest(episode['golden'])))
                task = Task(key, episode['question'], env=self.name,
                            metadata={'task_checksum': task_hash, 'source_split': phase})
                self.tasks[key] = task
                self.inputs[key] = episode
                tasks.append(task)
            self._splits[phase] = tuple(tasks)
        return self._splits

    def grade(self, rows):
        result = []
        for row in rows:
            task = row.task
            if task is None or self.tasks.get(task.task_id) != task or row.status != 'finished' or not row.messages:
                raise ValueError('Missing complete SpreadsheetBench execution')
            receipt = row.messages[-1]
            if any(receipt.get(k) != v for k, v in {'type': 'RSEWorkbookVerifier', 'task_id': task.task_id,
                    'task_checksum': task.metadata['task_checksum'], 'scorer_sha256': SCORER_SHA256}.items()
            ) or type(receipt.get('passed')) is not bool:
                raise ValueError('Invalid workbook score receipt')
            require_digest(receipt.get('workbook_sha256'))
            result.append(replace(row, metrics={**row.metrics, self.primary_metric: float(receipt['passed'])}))
        return tuple(result)


def create(services):
    settings = services.config
    return RSESpreadsheet(settings, SpreadsheetRelease(settings['root'], settings['roster']))
