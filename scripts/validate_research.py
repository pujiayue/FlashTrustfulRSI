#!/usr/bin/env python3
"""Offline research delivery checks: no model API, network or third-party code."""
from pathlib import Path
import hashlib
import json
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'research' / 'trustworthiness'


def validate():
    manifest = json.loads((BASE / 'manifest.json').read_text())
    columns = json.loads((BASE / 'feishu-columns.json').read_text())
    names = [c['chinese_name'] for c in columns]
    assert len(names) == len(set(names)) == 46
    index = [json.loads(s) for s in (BASE / 'index.jsonl').read_text().splitlines()]
    assert len(index) == manifest['paper_count']
    assert len({x['paper_id'] for x in index}) == len(index)
    counts = Counter()
    paths = set()
    for ref in index:
        path = BASE / ref['path']
        assert path.resolve().is_relative_to(BASE.resolve()), ref['path']
        assert path.is_file() and path.suffix == '.jsonl', ref['path']
        assert len(path.read_text().splitlines()) == 1, path
        assert hashlib.sha256(path.read_bytes()).hexdigest() == ref['sha256'], path
        paper = json.loads(path.read_text())
        assert paper['schema_version'] == 'ftrsi.paper-review.v2', path
        assert paper['taxonomy_version'] == manifest['taxonomy_version'], path
        assert paper['paper_id'] == ref['paper_id'], path
        assert paper['primary_attribute'] == ref['primary_attribute'], path
        assert path.parent.name.startswith(ref['primary_attribute'] + '_'), path
        assert ref['primary_attribute'] in {'T1', 'T2', 'T3', 'T4', 'T5'}, path
        assert set(paper['cross_attributes']) <= {'T1', 'T2', 'T3', 'T4', 'T5'}, path
        assert paper['primary_attribute'] not in paper['cross_attributes'], path
        fields = paper['feishu_fields']
        assert set(fields) == set(names), path
        assert all(isinstance(v, str) and v.strip() for v in fields.values()), path
        assert fields['调研负责人'] == paper['owner'] == ref['owner'], path
        assert paper['owner'] == {'T1':'pjy', 'T2':'qky', 'T3':'pjy', 'T4':'wzh', 'T5':'pjy'}[paper['primary_attribute']], path
        assert paper['integration']['can_apply_to_all_combinations'] is False, path
        assert paper['sources'], path
        assert paper['verification']['new_model_calls'] == 0, path
        paths.add(path.resolve())
        counts[paper['primary_attribute']] += 1
    assert paths == {p.resolve() for p in BASE.glob('T*/*.jsonl')}, 'Orphan/missing paper file'
    assert dict(counts) == manifest['counts_by_primary_attribute'], counts
    assert index == manifest['files'], 'Manifest and index disagree'
    return {'status':'passed', 'papers':len(index), 'columns_per_paper':46,
            'counts':dict(sorted(counts.items())), 'model_calls':0,
            'formal_experiments_started':False}


if __name__ == '__main__':
    print(json.dumps(validate(), ensure_ascii=False, indent=2))
