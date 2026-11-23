import importlib.util
from pathlib import Path
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from flashtrustfulrsi.api import Services, audit_plugins, create_benchmark, create_plugin, preflight


class TemplateIntegration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        template = Path(__file__).resolve().parents[2] / 'examples/plugins/template'
        project = tomllib.loads((template / 'pyproject.toml').read_text())['project']
        metadata = self.root / 'flashtrustfulrsi_example_plugins-0.1.0.dist-info'
        metadata.mkdir()
        (metadata / 'METADATA').write_text(f"Name: {project['name']}\nVersion: {project['version']}\n")
        declarations = project['entry-points']['flashtrustfulrsi.plugins']
        (metadata / 'entry_points.txt').write_text('[flashtrustfulrsi.plugins]\n' +
            ''.join(f'{name} = {target}\n' for name, target in declarations.items()))
        self.enterContext(patch.object(sys, 'path', [str(self.root), str(template), *sys.path]))

    def test_passive_entrypoint_admits_only_declared_roles_and_complete_pairs(self):
        metric, = audit_plugins(['example-evidence-coverage'], self.root)
        row = SimpleNamespace(task=SimpleNamespace(task_id='one'), status='finished')
        failed = SimpleNamespace(task=SimpleNamespace(task_id='two'), status='error')
        result = metric.evaluate(SimpleNamespace(before=(row, failed), after=(failed, row)))
        self.assertEqual(result, {'status': 'ok', 'numerator': 1, 'denominator': 2, 'value': 0.5})
        empty = metric.evaluate(SimpleNamespace(before=(), after=()))
        self.assertEqual((empty['status'], empty['value']), ('not_applicable', None))
        declared, = preflight([metric.name], {'paired_tasks': True})['plugins']
        self.assertFalse(declared['runtime_verified'])
        with self.assertRaises(ValueError):
            audit_plugins(['example-context-binding'], self.root)

    @unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'native FlashRSI is optional')
    async def test_native_rollout_and_benchmark_entrypoints_use_the_same_task(self):
        from flashrsi.core import Agent, Benchmark, Trajectory

        class ScriptedAgent(Agent):
            name = 'fixture-agent'

            async def _run(self, prompt, working_dir=None):
                return Trajectory(output='alpha')

        benchmark = create_benchmark({'name': 'example-two-labels',
                                      'ids_by_split': {'test': ['fixture-one']}}, directory=self.root)
        self.assertIsInstance(benchmark, Benchmark)
        binding = create_plugin('example-context-binding', 'harness', Services(self.root))
        self.assertFalse(binding.capabilities()['memory_write'])
        agent = binding.bind(ScriptedAgent())
        tasks = benchmark.load()['test']
        graded = benchmark.grade(await agent.rollout(tasks))
        self.assertEqual([row.task for row in graded], list(tasks))
        self.assertEqual(graded.score, 1)
