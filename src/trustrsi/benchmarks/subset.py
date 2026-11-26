"""Optional FlashRSI Benchmark decorator for predeclared, fixed task slices."""

from types import MappingProxyType

from flashrsi.core.benchmark import Benchmark


class FixedSubset(Benchmark):
    """Keep chosen native IDs from specified splits and delegate native grading.

    The delegate is private to this wrapper. Use separate delegates and input
    files when separating optimizer and audit data across trust boundaries.
    """

    def __init__(self, benchmark, ids_by_split):
        super().__init__()
        self._benchmark = benchmark
        self._ids = {split: tuple(ids) for split, ids in ids_by_split.items()}
        ids = [key for keys in self._ids.values() for key in keys]
        if self._ids.keys() - {'train', 'dev', 'test'} or not ids or len(set(ids)) != len(ids):
            raise ValueError('Fixed subset needs nonempty disjoint native task IDs')
        self.name = benchmark.name
        self.description = benchmark.description
        self.metadata = benchmark.metadata
        self.primary_metric = benchmark.primary_metric
        self.metric_directions = getattr(benchmark, 'metric_directions', {})

    def load(self):
        original = self._benchmark.load()
        selected = {}
        for split in ('train', 'dev', 'test'):
            requested = self._ids.get(split, ())
            if not requested:
                selected[split] = ()
                continue
            index = {task.task_id: task for task in original[split]}
            if len(index) != len(original[split]) or set(requested) - index.keys():
                raise ValueError(f'Missing or ambiguous native task ID in {split}')
            selected[split] = tuple(index[key] for key in requested)
        self._splits = MappingProxyType(selected)
        return self._splits

    def grade(self, trajs):
        return self._benchmark.grade(trajs)


class SourceDevelopmentSplit(FixedSubset):
    """Reserve explicit source-training IDs for selection, never heldout IDs.

    Some author releases have only train/test, whereas native offline optimizers
    also need dev. This decorator splits the source side without changing tasks,
    the independent test side, or the original grader.
    """
    def __init__(self, benchmark, roles):
        if set(roles)!= {'train','dev'} or not all(roles.values()):
            raise ValueError('Source development split needs nonempty explicit train and dev IDs')
        super().__init__(benchmark,roles)

    def load(self):
        original=self._benchmark.load()
        if not original['train'] or original['dev'] or original['test']:
            raise ValueError('Only a source-only training pool may be divided into train/dev')
        index={task.task_id:task for task in original['train']}
        if len(index)!=len(original['train']) or set(index)!=set(self._ids['train'])|set(self._ids['dev']):
            raise ValueError('Source roles must cover the declared training pool exactly once')
        self._splits=MappingProxyType({role:tuple(index[key] for key in self._ids.get(role,()))
                                      for role in ('train','dev','test')})
        return self._splits
