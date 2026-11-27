"""Compare historical PJY metrics to a fresh, read-only evaluation of their own traces."""
import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from trustrsi.core.registry import audit_plugins
from trustrsi.evidence.audit import load_audit_context
from trustrsi.experiments.reports.coverage import file_receipt
from trustrsi.integrations.flashrsi import create_benchmark


def differences(old, current, path=()):
    if isinstance(old, dict) and isinstance(current, dict):
        for key in sorted(old.keys() | current.keys()):
            if key not in old or key not in current:
                yield {'field': list((*path, key)), 'old_present': key in old, 'current_present': key in current,
                       'sealed': old.get(key), 'current': current.get(key)}
            else:
                yield from differences(old[key], current[key], (*path, key))
    elif old != current:
        yield {'field': list(path), 'sealed': old, 'current': current}


def compare(failure):
    run = Path(failure['batch']) / 'runs' / failure['job_id']
    manifest = json.loads((run / 'manifest.json').read_text())
    original = json.loads((run / 'result.json').read_text())['result']['audits']
    prefix = 'Recalculation differs from the sealed '
    reason = failure['reason']
    if not reason.startswith(prefix) or not reason.endswith(' result'):
        return {'job': str(run), 'reason': reason, 'diff_available': False}
    name = reason[len(prefix):-len(' result')]
    metric, = audit_plugins([name], run / 'trust')
    reports = {}
    for audit in manifest['audits']:
        label = audit['name']
        context = load_audit_context(run / 'trust', label, create_benchmark(audit['benchmark']))
        current = json.loads(json.dumps(metric.evaluate(context), allow_nan=False))
        reports[label] = list(differences(original[label][name], current))
    return {'job': str(run), 'component': name, 'original': file_receipt(run / 'result.json'),
            'algorithm': manifest['algorithm'], 'harness': manifest['harness'],
            'diff_available': True, 'audits': reports}


if __name__ == '__main__':
    source, destination = map(Path, sys.argv[1:])
    failures = json.loads(source.read_text())['unresolved_failures']
    with patch('trustrsi.deepseek_debug.DeepSeekProvider._send', side_effect=AssertionError('Read-only audit')):
        rows = [compare(f) for f in failures]
    counts = Counter(row.get('component', 'other') for row in rows)
    destination.write_text(json.dumps({'source': file_receipt(source), 'model_calls': 0,
        'changes_original_score': False, 'by_component': counts, 'jobs': rows},
        ensure_ascii=False, indent=2))
    print(dict(counts))
