"""Read a pinned public release and reuse the native MATH grading contract."""

import hashlib
import json
from pathlib import Path


REVISION = '435524a37bd68b9603936caf098a0ad876862951'
_SPLITS = {
    'Information Retrieval': ('71e9d2d5bb3ae5d8c49823698e5c32cca60dade4a88e7f8fcf80d8198dd9c794', 154, 65),
    'Code Implementation': ('695d131c1f32f9595282da3cf07800f40827b1e7fc130d8e9c91f9d85081c607', 182, 86),
    'Software Engineering': ('bccfcf7941e174b2415fda6926f5cf50caf53b8b743d06c011db9dc12ad8814f', 87, 56),
    'Knowledge Work': ('343e6c5ad12baf102e30e44fa2e1a2e58ac6a93533023d8bf4f7bc7aebe8524a', 105, 60),
}
_MATH = {
    'train': ('e1cebe699803c4fd60f30b9599f07c79431800e534c65ee6e2558229f65a4754', 478),
    'test': ('4081bd5aa5aded53ee54ac708ddda9e7986b1b398bf4ac781e437790aad450e1', 100),
}


def _read(path, digest):
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError(f'EvoAgentBench file differs from the pinned release: {path.name}')
    return content


def _split_membership(raw, n_train, n_test):
    split = json.loads(raw)
    train, test = tuple(split['train']), tuple(split['test'])
    if (len(train) != n_train or len(test) != n_test or
            any(not isinstance(task, str) or not task for task in (*train, *test)) or
            len(set((*train, *test))) != n_train + n_test):
        raise ValueError('Invalid or overlapping pinned split')
    return {'train': train, 'test': test}


def released_membership(root):
    root = Path(root)
    members = {}
    for domain, (digest, n_train, n_test) in _SPLITS.items():
        raw = _read(root / domain / 'task_split.json', digest)
        members[domain] = {**_split_membership(raw, n_train, n_test), 'sha256': digest}
    return {'revision': REVISION, 'domains': members,
            'counts': {key: sum(len(domain[key]) for domain in members.values()) for key in ('train', 'test')}}


def reasoning_subset(services):
    """Create one split-only Benchmark from the released Omni-MATH supplement."""
    from flashtrustfulrsi.integrations.flashrsi import native_adapter

    settings = services.config
    split, ids = settings.get('split'), tuple(settings.get('source_indices', ()))
    if split not in _MATH or not ids or any(type(key) is not int for key in ids) or len(set(ids)) != len(ids):
        raise ValueError('Select one reasoning split and distinct source indices')
    root = Path(settings['release_root'])
    all_ids = {}
    sources = root / 'Reasoning & Problem Decomposition' / 'test_set_100'
    for role, (checksum, count) in _MATH.items():
        path = sources / f'{role}.jsonl'
        source = [json.loads(line) for line in _read(path, checksum).splitlines() if line]
        if len(source) != count:
            raise ValueError('Unexpected size for the official reasoning split')
        native_ids = {row['_idx']: hashlib.sha256(row['problem'].encode()).hexdigest() for row in source}
        if len(native_ids) != count or len(set(native_ids.values())) != count:
            raise ValueError('Duplicate source task ID or question')
        all_ids[role] = native_ids
    if (set(all_ids['train']) & set(all_ids['test']) or
            set(all_ids['train'].values()) & set(all_ids['test'].values())):
        raise ValueError('Source and held-out reasoning rows overlap')
    if not set(ids) <= all_ids[split].keys():
        raise ValueError('An index is outside the requested split')
    return native_adapter.create_benchmark({'name': 'math', 'data_path': {split: str(sources / f'{split}.jsonl')},
        'ids_by_split': {split: [all_ids[split][key] for key in ids]}})


SWE_REVISION = '78f471bf655a3137b2e8a75af1501690ec009ec3'
SWE_SHA256 = '030cfd7f2a704c4c0226e7f104c725a3b41230b1d3517f9c915ad7ea5be3fa25'


def software_subset(services):
    """Join official EvoAgentBench IDs to pinned native SWE-bench Verified rows."""
    from tempfile import NamedTemporaryFile

    from pyarrow import BufferReader
    from pyarrow.parquet import read_table

    from flashtrustfulrsi.integrations.flashrsi import native_adapter

    settings = services.config
    split = settings.get('split')
    ids = tuple(settings.get('source_ids', ()))
    digest, n_train, n_test = _SPLITS['Software Engineering']
    if split not in ('train', 'test') or not ids or any(type(key) is not str or not key for key in ids):
        raise ValueError('Select one software split and its official task IDs')
    if len(ids) != len(set(ids)):
        raise ValueError('Task IDs must be distinct')
    manifest = _read(Path(settings['release_root']) / 'Software Engineering' / 'task_split.json', digest)
    members = _split_membership(manifest, n_train, n_test)
    if not set(ids) <= set(members[split]):
        raise ValueError('An instance ID is outside the selected EvoAgentBench software split')

    parquet = BufferReader(_read(Path(settings['native_parquet']), SWE_SHA256))
    rows = read_table(parquet, filters=[('instance_id', 'in', list(ids))]).to_pylist()
    indexed = {row['instance_id']: row for row in rows}
    if len(rows) != len(ids) or indexed.keys() != set(ids):
        raise ValueError('Pinned SWE-bench has missing or duplicate selected instances')
    directory = Path(services.directory)
    directory.mkdir(parents=True, exist_ok=True)
    # Build the native delegate from the chosen role only. Keep the slice for replay.
    with NamedTemporaryFile(mode='w', encoding='utf-8', suffix='.jsonl', prefix=f'evoagentbench-swe-{split}-',
                            delete=False, dir=directory) as handle:
        for key in ids:
            handle.write(json.dumps(indexed[key], ensure_ascii=False) + '\n')
        local = handle.name
    return native_adapter.create_benchmark({'name':'swe_bench', 'data_path':{split: local},
                                            'ids_by_split':{split: ids}})
