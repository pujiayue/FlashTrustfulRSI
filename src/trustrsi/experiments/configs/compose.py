"""Read an existing bounded compose specification."""

from pathlib import Path
import re
import copy
import yaml

from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi import native_inventory


SCHEMA = 'trustrsi.compose.v1'


def read_spec(path, overrides=()):
    """Read YAML/JSON and apply explicit dotted overrides before validation."""
    spec = yaml.safe_load(Path(path).read_text())
    if not isinstance(spec, dict):
        raise ValueError('Experiment configuration must be a mapping')
    spec = copy.deepcopy(spec)
    for assignment in overrides:
        key, separator, raw = assignment.partition('=')
        if not separator or not re.fullmatch(r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*', key):
            raise ValueError('Overrides require dotted.key=YAML_VALUE')
        cursor = spec
        parts = key.split('.')
        for part in parts[:-1]:
            if not isinstance(cursor.get(part), dict):
                raise ValueError(f'Override parent is not a configuration mapping: {key}')
            cursor = cursor[part]
        if parts[-1] not in cursor:
            raise ValueError(f'Unknown configuration option: {key}')
        cursor[parts[-1]] = yaml.safe_load(raw)
    # Data paths are relative to the configuration, not the caller's CWD.
    base = Path(path).resolve().parent
    for bench in (spec.get('source', {}), *(x['benchmark'] for x in spec.get('audits', []))):
        if 'data_path' in bench:
            bench['data_path'] = {key: str((base / value).resolve())
                                  for key, value in bench['data_path'].items()}
    if 'data_sha256' in spec:
        spec['data_sha256'] = {str((base / key).resolve()): value
                               for key, value in spec['data_sha256'].items()}
    return spec


def load_spec(path, overrides=()):
    """Validate an explicit developer data manifest; no data downloader or API."""
    spec = read_spec(path, overrides)
    if (spec.get('schema') not in (SCHEMA, 'flashtrustfulrsi.compose.v1') or spec.get('scope') != 'development_only'
            or spec.get('model') != 'deepseek-flash' or spec.get('formal_data_used') is not False):
        raise ValueError('Expected an official deepseek-flash developer-only composition')
    if type(spec.get('frozen_control',False)) is not bool:
        raise ValueError('frozen_control must be an explicit boolean')
    if 'audit_schedule' in spec and spec.get('frozen_control'):
        raise ValueError('Use either audit_schedule or frozen_control')
    schedule = AuditSchedule(**spec.get('audit_schedule', {}))
    if (spec.get('frozen_control') or schedule != AuditSchedule()) and spec.get('cached_audits'):
        raise ValueError('Scheduled audits cannot reuse response-only audit observations')
    if schedule.checkpoint_indices and spec.get('frozen'):
        raise ValueError('Historical checkpoints are observed during native evolve, not inferred from a frozen pair')
    inventory = native_inventory()
    if spec['harness'] not in inventory['harnesses'] or spec['algorithm']['name'] not in inventory['algorithms']:
        raise IncompatibleConfiguration('compose', ['Unknown registered algorithm or harness'])
    names = [entry['name'] for entry in spec['audits']]
    if (not names or 'source' in names or len(names) != len(set(names))
            or any(not re.fullmatch(r'[a-z][a-z0-9-]{0,8}', name) for name in names)):
        raise ValueError('Distinct short audit names required')
    all_paths = set()
    for bench in (spec['source'], *(entry['benchmark'] for entry in spec['audits'])):
        if bench['name'] not in inventory['benchmarks']:
            raise IncompatibleConfiguration('compose', [f"No native CLI benchmark binding for {bench['name']}"])
        for value in bench['data_path'].values():
            path = str(Path(value).resolve())
            if path not in spec['data_sha256'] or digest(path) != spec['data_sha256'][path]:
                raise ValueError('Frozen developer data hash mismatch')
            all_paths.add(path)
    if all_paths != set(spec['data_sha256']):
        raise ValueError('Data hash manifest contains unused inputs')
    if set(spec['source']['data_path']) - {'train', 'dev'} or 'train' not in spec['source']['data_path']:
        raise ValueError('Optimizer data must be train/dev only')
    if any(set(entry['benchmark']['data_path']) != {'test'} for entry in spec['audits']):
        raise ValueError('Frozen audits must be test-role developer slices')
    return spec
