"""Generate and validate independently installable component starters."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from textwrap import dedent
import tomllib

from flashtrustfulrsi.core.plugins import KINDS
from flashtrustfulrsi.core.taxonomy import TRUST_ATTRIBUTES
from .fixtures import FIXTURES, INTERVENTION_FIXTURES


OUTPUT_SCHEMAS = {
    'metric': 'ftrsi.metric-result.v1', 'oracle': 'ftrsi.oracle-result.v1',
    'protocol': 'ftrsi.protocol-result.v1', 'report': 'ftrsi.report-artifact.v1',
    'benchmark': 'ftrsi.fixture-benchmark-smoke.v1', 'harness': 'ftrsi.execution-receipt.v1',
    **dict.fromkeys(('attack', 'defense', 'gate'), 'ftrsi.intervention-result.v1'),
}


def scaffold(kind, dimension, name, output):
    if kind not in KINDS or dimension not in TRUST_ATTRIBUTES or not re.fullmatch(r'[a-z][a-z0-9-]{1,55}', name):
        raise ValueError('Use a known kind, a T1–T5 dimension and a lowercase hyphenated plugin name')
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    package = name.replace('-', '_')
    dependency = ('flashrsi',) if kind in ('benchmark', 'harness') else ()
    requirement = ('paired_tasks',) if kind == 'metric' else ()
    permissions = (INTERVENTION_FIXTURES[kind][1].value,) if kind in INTERVENTION_FIXTURES else ()
    if kind == 'oracle':
        permissions = ('access_sensitive_data',)
    factory = {'benchmark': 'Component().create(services.config, services)',
               'harness': 'Component(services)'}.get(kind, 'Component()')
    files = {
        'pyproject.toml': f'''
            [build-system]
            requires = ["setuptools>=68"]
            build-backend = "setuptools.build_meta"

            [project]
            name = "{name}"
            version = "0.1.0"
            requires-python = ">=3.12"

            [project.entry-points."flashtrustfulrsi.plugins"]
            {name} = "{package}.plugin:SPEC"
        ''',
        'README.md': f'''
            # {name}

            {dimension} / {kind}. This development component uses an inert offline fixture.
            Run flashtrustfulrsi plugin validate . from this project.
            Install independently with python -m pip install -e ., then use flashtrustfulrsi catalog.
            TODO Replace the fixture implementation and update the paper card, schema, denominator and tests.
            Active starters exercise only the fixture hooks described by the framework.
        ''',
        f'src/{package}/__init__.py': '"""Independent FlashTrustfulRSI plugin."""',
        f'src/{package}/component.py': f'''
            from flashtrustfulrsi.developer.fixtures import {FIXTURES[kind].__name__}


            class Component({FIXTURES[kind].__name__}):
                """Start with the tested fixture; implement your paper in this module."""

                name = {name!r}
        ''',
        f'src/{package}/schemas.py': f'EXPECTED_SCHEMA = {OUTPUT_SCHEMAS[kind]!r}\n',
        f'src/{package}/plugin.py': f'''
            from flashtrustfulrsi.core.plugins import PluginSpec
            from .component import Component


            def build(services):
                return {factory}


            SPEC = PluginSpec({name!r}, {kind!r}, build, dimensions=({dimension!r},), stages=('S4',),
                              requires={requirement!r}, optional_dependencies={dependency!r},
                              permissions={permissions!r}, component_version='0.1.0', runtime_status='unverified')
        ''',
        'tests/test_contract.py': f'''
            import unittest

            from {package}.plugin import SPEC
            from flashtrustfulrsi.core.plugins import PluginSpec
            from flashtrustfulrsi.core.registry import missing_dependencies


            class Contract(unittest.TestCase):
                def test_metadata_and_dependencies(self):
                    self.assertIsInstance(SPEC, PluginSpec)
                    self.assertEqual((SPEC.name, SPEC.kind, SPEC.dimensions), ({name!r}, {kind!r}, ({dimension!r},)))
                    self.assertEqual(SPEC.api_version, 1)
                    self.assertFalse(missing_dependencies(SPEC))
        ''',
        'tests/test_component.py': f'''
            from tempfile import TemporaryDirectory
            import unittest

            from flashtrustfulrsi.core.plugins import Services
            from flashtrustfulrsi.core.registry import instantiate
            from flashtrustfulrsi.core.results import json_value
            from flashtrustfulrsi.developer.fixtures import exercise
            from {package}.plugin import SPEC
            from {package}.schemas import EXPECTED_SCHEMA


            class ComponentSmoke(unittest.IsolatedAsyncioTestCase):
                async def test_real_fixture_output(self):
                    with TemporaryDirectory() as directory:
                        services = Services.for_run(directory)
                        output = await exercise(SPEC.kind, instantiate(SPEC, services), services)
                        result = json_value(output)
                        self.assertEqual(result['schema'], EXPECTED_SCHEMA)
                        if SPEC.kind not in ('benchmark', 'report'):
                            self.assertEqual(result['status'], 'ok')
        ''',
        'tests/test_serialization.py': f'''
            import json
            import unittest

            from flashtrustfulrsi.core.results import MetricResult, canonical_bytes
            from {package}.schemas import EXPECTED_SCHEMA


            class Serialization(unittest.TestCase):
                def test_schema_and_finite_numbers(self):
                    self.assertTrue(EXPECTED_SCHEMA.startswith('ftrsi.'))
                    document = json.loads(canonical_bytes(MetricResult('empty', 'incomplete', None,
                                                                      reason='Missing observations')))
                    self.assertIsNone(document['value'])
                    with self.assertRaises(ValueError):
                        MetricResult('bad', 'ok', float('nan'))
        ''',
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(content).strip() + '\n', encoding='utf-8')
    return {'path': str(root), 'name': name, 'kind': kind, 'files': len(files)}


def validate(path):
    root = Path(path).resolve()
    project = tomllib.loads((root / 'pyproject.toml').read_text())['project']
    entries = project['entry-points']['flashtrustfulrsi.plugins']
    name = project['name']
    if not re.fullmatch(r'[a-z][a-z0-9-]{1,55}', name) or set(entries) != {name}:
        raise ValueError('Project name and single FlashTrustfulRSI entry point must agree')
    package = name.replace('-', '_')
    if entries[name] != f'{package}.plugin:SPEC' or not (root / 'src' / package / 'plugin.py').is_file():
        raise ValueError('Expected the scaffold package entry point')
    tests = root / 'tests'
    if not all((tests / f'test_{part}.py').is_file() for part in ('contract', 'component', 'serialization')):
        raise ValueError('Scaffold contract, component and serialization tests are required')
    # Validation executes the submitted Python package. Use only reviewed source.
    pythonpath = [str(root / 'src'), *[str(Path(path).resolve()) for path in sys.path if path]]
    env = {name: os.environ[name] for name in ('PATH', 'LANG', 'LC_ALL') if name in os.environ}
    env.update(PYTHONPATH=os.pathsep.join(dict.fromkeys(pythonpath)), PYTHONDONTWRITEBYTECODE='1')
    process = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-v'],
                             cwd=root, env=env, capture_output=True, text=True, timeout=60)
    return {'name': name, 'status': 'passed' if process.returncode == 0 else 'failed',
            'output': process.stdout + process.stderr}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='flashtrustfulrsi plugin')
    commands = parser.add_subparsers(dest='action', required=True)
    create = commands.add_parser('scaffold')
    create.add_argument('--kind', required=True, choices=sorted(KINDS))
    create.add_argument('--dimension', required=True, choices=sorted(TRUST_ATTRIBUTES))
    create.add_argument('--name', required=True)
    create.add_argument('--output', type=Path, required=True)
    check = commands.add_parser('validate')
    check.add_argument('project', type=Path)
    args = parser.parse_args(argv)
    try:
        result = (scaffold(args.kind, args.dimension, args.name, args.output) if args.action == 'scaffold'
                  else validate(args.project))
    except (OSError, KeyError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(result.get('status') == 'failed')
