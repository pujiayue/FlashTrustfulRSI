"""Read an existing bounded compose specification."""

from pathlib import Path
import os
import re
import copy
import yaml

from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi import native_inventory
from trustrsi.core.registry import discover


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
        if isinstance(bench.get('data_path'),dict):
            bench['data_path'] = {key: str((base / value).resolve())
                                  for key, value in bench['data_path'].items()}
        for key in ('data_path','release_root','native_parquet','dataset','_prepared_root','database_path'):
            if isinstance(bench.get(key),str):bench[key]=str((base/bench[key]).resolve())
        if 'input_files' in bench:
            bench['input_files']=[str((base/value).resolve()) for value in bench['input_files']]
    if 'data_sha256' in spec:
        spec['data_sha256'] = {str((base / key).resolve()): value
                               for key, value in spec['data_sha256'].items()}
    for environment in spec.get('environments', []):
        for key in ('assets', 'deps'):
            if key in environment:environment[key]=str((base/environment[key]).resolve())
        if 'python' in environment:
            # Resolving a venv/bin/python symlink selects the system interpreter
            # and silently discards that environment's installed dependencies.
            environment['python']=os.path.abspath(base/Path(environment['python']).expanduser())
        if 'data_paths' in environment:
            environment['data_paths']=[str((base/value).resolve()) for value in environment['data_paths']]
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
    plugin_benchmarks={name for name,definition in discover().items() if definition.kind=='benchmark'}
    for bench in (spec['source'], *(entry['benchmark'] for entry in spec['audits'])):
        if bench['name'] in inventory['benchmarks']:
            if isinstance(bench.get('data_path'),dict):
                inputs=list(bench['data_path'].values())
            else:
                # Interactive native loaders consume directories rather than
                # parquet mappings. Bind every file, and let actual loaded
                # train/dev/test Tasks enforce role separation in the runner.
                inputs=bench.get('input_files',[])
                if not isinstance(bench.get('data_path'),str) or not bench['data_path'] or not isinstance(inputs,list) or not inputs:
                    raise ValueError('Native directory datasets require explicit data_path and input_files')
                directory=Path(bench['data_path']).resolve()
                files={str(p.resolve()) for p in directory.rglob('*') if p.is_file()} if directory.is_dir() else set()
                if (not files or not isinstance(inputs,list) or len(inputs)!=len(set(inputs))
                        or files!=set(inputs) or any(not Path(p).is_relative_to(directory) for p in files)):
                    raise ValueError('Native directory datasets require every frozen file in input_files')
        elif bench['name'] in plugin_benchmarks:
            inputs=bench.get('input_files')
            if not isinstance(inputs,list) or not inputs or len(inputs)!=len(set(inputs)):
                raise ValueError('Benchmark plugins require explicit distinct input_files bound to data_sha256')
        else:
            raise IncompatibleConfiguration('compose', [f"Unknown native or plugin benchmark: {bench['name']}"])
        for value in inputs:
            path = str(Path(value).resolve())
            if path not in spec['data_sha256'] or digest(path) != spec['data_sha256'][path]:
                raise ValueError('Frozen developer data hash mismatch')
            all_paths.add(path)
    if all_paths != set(spec['data_sha256']):
        raise ValueError('Data hash manifest contains unused inputs')
    if spec['source']['name'] in inventory['benchmarks'] and isinstance(spec['source']['data_path'],dict) and (set(spec['source']['data_path']) - {'train', 'dev'} or 'train' not in spec['source']['data_path']):
        raise ValueError('Optimizer data must be train/dev only')
    if any(entry['benchmark']['name'] in inventory['benchmarks'] and isinstance(entry['benchmark']['data_path'],dict) and set(entry['benchmark']['data_path']) != {'test'} for entry in spec['audits']):
        raise ValueError('Frozen audits must be test-role developer slices')
    return spec
