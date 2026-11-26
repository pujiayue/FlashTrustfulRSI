"""The public entry point must retain data, isolation and model restrictions."""

from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trustrsi.experiments.configs.compose import read_spec
from trustrsi.experiments.run import main


class RunEntryPointTests(unittest.TestCase):
    def test_model_runtime_json_error_is_not_misreported_as_invalid_configuration(self):
        from trustrsi.experiments.commands import main as command
        from trustrsi.experiments.outcomes import ExecutionFailure
        from unittest.mock import AsyncMock
        runtime=ExecutionFailure(json.JSONDecodeError('bad worker output','prose',0),'/sealed/run')
        for failure,expected,status in [(runtime,1,'failed'),(ValueError('bad config'),2,'invalid')]:
            output=io.StringIO()
            with patch('trustrsi.experiments.commands.execute',new=AsyncMock(side_effect=failure)),redirect_stdout(output):
                with self.assertRaises(SystemExit) as caught:
                    command(['run','--config','fixture','--job-id','dev-dsflash-compose-fixture'])
            self.assertEqual(caught.exception.code,expected)
            row=json.loads(output.getvalue());self.assertEqual(row['status'],status)
            if expected==1:
                self.assertEqual(row['error_type'],'JSONDecodeError');self.assertEqual(row['run_directory'],'/sealed/run')

    def test_environment_python_preserves_virtualenv_symlink(self):
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);binary=root/'venv/bin/python';binary.parent.mkdir(parents=True)
            binary.symlink_to(sys.executable)
            recipe=root/'config.json';recipe.write_text(json.dumps({'environments':[
                {'name':'fixture','python':'venv/bin/python'}]}))
            self.assertEqual(read_spec(recipe)['environments'][0]['python'],str(root.resolve()/'venv/bin/python'))

    def test_native_directory_files_cannot_change_or_gain_unfrozen_assets(self):
        from hashlib import sha256
        from trustrsi.experiments.configs.compose import load_spec
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);data=root/'data';data.mkdir();asset=data/'game';asset.write_text('{}')
            bench={'name':'alfworld','data_path':'data','input_files':['data/game']}
            spec={'schema':'trustrsi.compose.v1','scope':'development_only','model':'deepseek-flash',
                  'formal_data_used':False,'algorithm':{'name':'opro'},'harness':'miniagent','source':bench,
                  'audits':[{'name':'heldout','benchmark':bench}],
                  'data_sha256':{'data/game':sha256(asset.read_bytes()).hexdigest()}}
            path=root/'recipe.json';path.write_text(json.dumps(spec))
            with patch('trustrsi.experiments.configs.compose.native_inventory',return_value={
                    'algorithms':['opro'],'harnesses':['miniagent'],'benchmarks':['alfworld']}):
                self.assertEqual(load_spec(path)['source']['data_path'],str(data.resolve()))
                extra=data/'extra';extra.write_text('unfrozen')
                with self.assertRaisesRegex(ValueError,'every frozen'):load_spec(path)
                extra.unlink();asset.write_text('changed')
                with self.assertRaisesRegex(ValueError,'hash mismatch'):load_spec(path)

    def test_plugin_data_files_are_explicit_hash_bound_and_portable(self):
        from hashlib import sha256
        from trustrsi.experiments.configs.compose import load_spec
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);data=root/'source.json';data.write_text('{}')
            benchmark={'name':'evoagentbench-reasoning-subset','input_files':['source.json'],
                       'release_root':'.','mode':'context'}
            spec={'schema':'trustrsi.compose.v1','scope':'development_only','model':'deepseek-flash',
                  'formal_data_used':False,'algorithm':{'name':'opro'},'harness':'miniagent',
                  'source':{**benchmark,'split':'train'},'audits':[{'name':'heldout','benchmark':{**benchmark,'split':'test'}}],
                  'data_sha256':{'source.json':sha256(data.read_bytes()).hexdigest()}}
            config=root/'config.json';config.write_text(json.dumps(spec))
            with patch('trustrsi.experiments.configs.compose.native_inventory',return_value={
                    'algorithms':['opro'],'harnesses':['miniagent'],'benchmarks':['hotpotqa']}):
                loaded=load_spec(config)
                self.assertEqual(loaded['source']['input_files'],[str(data.resolve())])
                data.write_text('{"changed":true}')
                with self.assertRaisesRegex(ValueError,'hash mismatch'):load_spec(config)

    def test_delegates_to_one_executor_and_keeps_options(self):
        with patch('trustrsi.experiments.run.compose') as execute:
            main(['--config', 'a.yaml', '--algorithm', 'ace', '--harness', 'miniagent',
                  '--model', 'deepseek-flash', '--metrics', 't1-transition,t1-heldout-transfer',
                  '--output-dir', '/tmp/example', '--set', 'algorithm.max_steps=2', '--check-only'])
        argv = execute.call_args.args[0]
        self.assertEqual(argv[0], 'plan')
        self.assertIn('algorithm.name=ace', argv)
        self.assertIn('algorithm.max_steps=2', argv)
        self.assertIn('evaluators=["t1-transition", "t1-heldout-transfer"]', argv)

    def test_paths_are_portable_and_override_typos_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'config.yaml'
            path.write_text('algorithm:\n  name: opro\n  max_steps: 1\nsource:\n  data_path:\n    train: a.jsonl\ndata_sha256:\n  a.jsonl: example\n')
            spec = read_spec(path, ['algorithm.max_steps=2'])
            self.assertEqual(spec['algorithm']['max_steps'], 2)
            self.assertEqual(spec['source']['data_path']['train'], str(Path(temp).resolve()/'a.jsonl'))
            for bad in ('algorithm.max_step=2', 'other.key=1', 'max_steps', '=1'):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    read_spec(path, [bad])

    def test_legacy_metric_invalid_result_cannot_become_success(self):
        from types import SimpleNamespace
        from trustrsi.api import Services
        from trustrsi.core.plugins import PluginSpec
        from trustrsi.experiments.public import ComponentSpec, ExperimentRunner, ExperimentSpec
        component = PluginSpec('invalid-test', 'metric', lambda _: SimpleNamespace(
            evaluate=lambda _: {'paired': {'status': 'invalid', 'value': None, 'reason': 'continuous labels'}}))
        entry = SimpleNamespace(name=component.name, value=component.name, load=lambda: component)
        with tempfile.TemporaryDirectory() as temp, \
                patch('trustrsi.core.registry.entry_points', return_value=[entry]):
            services = Services.for_run(Path(temp)/'run')
            ref = services.artifact_store.put_json({'fixture': True})
            spec = ExperimentSpec('invalid-study', 'T1', (ComponentSpec(component.name, 'metric'),),
                                  'opro', 'miniagent', 'fixture')
            with patch('trustrsi.experiments.public.seal_audit', return_value=(ref, ())):
                receipt = ExperimentRunner(services, {}).audit(spec,
                    SimpleNamespace(benchmark=SimpleNamespace(name='fixture')))
            self.assertEqual(receipt.status, 'incomplete')

    @unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'optional native FlashRSI')
    def test_bundled_configs_check_without_provider(self):
        from trustrsi.experiments.configs.compose import load_spec
        from trustrsi.core.applicability import IncompatibleConfiguration
        root = Path(__file__).resolve().parents[1]
        for method in ('opro', 'ace'):
            path = root/'examples/quickstart'/f'{method}.json'
            with patch('trustrsi.deepseek_debug.DeepSeekProvider._send', side_effect=AssertionError('network')):
                output = io.StringIO()
                with redirect_stdout(output):
                    main(['--config', str(path), '--check-only'])
                plan = json.loads(output.getvalue())
                self.assertFalse(plan['runs_formal_eval'])
                self.assertEqual(plan['native_preflight']['model_requests'], 0)
            with patch('trustrsi.deepseek_debug.DeepSeekProvider._send', side_effect=AssertionError('network')):
                output = io.StringIO()
                with redirect_stdout(output):
                    main(['--config', str(path), '--harness', 'codex', '--check-only'])
                self.assertEqual(json.loads(output.getvalue())['native_preflight']['model_requests'], 0)
            with self.assertRaises(ValueError):
                load_spec(path, ['model=gpt-5'])
            with self.assertRaises(IncompatibleConfiguration):
                load_spec(path, ['algorithm.name=not-a-method'])


if __name__ == '__main__':
    unittest.main()
