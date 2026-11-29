import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from trustrsi.integrations.flashrsi.runtime import CHAT_HARNESSES, target_config
from trustrsi.legacy.composition_capabilities import runtime_capabilities


class SnapshotRuntimeTests(unittest.TestCase):
    def test_claude_local_connect_retries_only_backlog_failure(self):
        from errno import EAGAIN, EACCES
        from trustrsi.legacy.claude_entry import UnixConnection

        busy, connected, denied = Mock(), Mock(), Mock()
        busy.connect.side_effect = BlockingIOError(EAGAIN, 'local backlog')
        denied.connect.side_effect = PermissionError(EACCES, 'denied')
        with patch('trustrsi.legacy.claude_entry.socket.socket', side_effect=[busy, connected, denied]) as make:
            with patch('trustrsi.legacy.claude_entry.time.sleep') as delay:
                relay = UnixConnection('local')
                relay.connect()
                self.assertIs(relay.sock, connected)
                delay.assert_called_once()
            with self.assertRaises(PermissionError):
                UnixConnection('local').connect()
            self.assertEqual(make.call_count, 3)
        busy.close.assert_called_once()
        denied.close.assert_called_once()
        connected.connect.assert_called_once_with('/model.sock')

    def test_snapshot_process_cpu_limit_is_explicit_and_applied_by_docker(self):
        from trustrsi.sandbox import DockerSandbox
        for value in (0, True, 3601):
            with self.assertRaises(ValueError):
                target_config('hermes', '/tmp/seed', {}, {'process_cpu_seconds': value})
        with self.assertRaises(ValueError):
            target_config('miniagent', '/tmp/seed', {}, {'process_cpu_seconds': 12})
        config = target_config('hermes', '/tmp/seed', {}, {'process_cpu_seconds': 12})
        sandbox = DockerSandbox(image='sha256:'+'a'*64, process_cpu_seconds=config['_trust_process_cpu_seconds'])
        argv = sandbox.command(['true'], name='ftrsi-test-limit')
        self.assertEqual(argv[argv.index('--ulimit') + 1], 'cpu=12:12')
        self.assertNotIn('_trust_process_cpu_seconds', target_config('hermes', '/tmp/seed', {}))

    def test_container_sandbox_is_explicit_and_codex_only(self):
        llm={'model_name':'deepseek-flash'}
        self.assertNotIn('sandbox',target_config('codex','/tmp/seed',llm))
        config=target_config('codex','/tmp/seed',llm,{'container_sandbox':True})
        self.assertEqual(config['sandbox'],'danger-full-access')
        self.assertIs(config['_trust_container_sandbox'],True)
        with self.assertRaises(ValueError):target_config('miniagent','/tmp/seed',llm,{'container_sandbox':True})
        with self.assertRaises(ValueError):target_config('codex','/tmp/seed',llm,{'container_sandbox':'yes'})

    def test_codex_reasoning_setting_is_explicit_and_does_not_rewrite_default(self):
        llm={'model_name':'deepseek-flash','max_tokens':8192}
        default=target_config('codex','/tmp/seed',llm)
        explicit=target_config('codex','/tmp/seed',llm,{'reasoning_effort':'none'})
        self.assertNotIn('reasoning_effort',default['llm'])
        self.assertEqual(explicit['llm']['reasoning_effort'],'none')
        self.assertNotIn('reasoning_effort',llm)
        with self.assertRaises(ValueError):target_config('miniagent','/tmp/seed',llm,{'reasoning_effort':'none'})

    def test_native_config_uses_explicit_nonstreaming_chat_and_no_secret(self):
        llm = {'model_name': 'deepseek-flash', 'api_key': 'no-secret',
               'base_url': 'http://model-gateway/v1', 'max_tokens': 4096}
        for name in CHAT_HARNESSES:
            result = target_config(name, '/tmp/seed', llm)
            self.assertFalse(result['llm']['stream'])
            self.assertEqual(result['llm']['api_mode'], 'chat_completions')
            self.assertEqual(result['timeout'], 600)
        self.assertNotIn('stream', llm)

    @unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'optional native FlashRSI')
    def test_all_new_harnesses_construct_without_any_model_calls(self):
        from trustrsi.experiments.run import main
        from contextlib import redirect_stdout
        import io,json
        config = Path(__file__).resolve().parents[1]/'examples/quickstart/opro.json'
        for harness in sorted(CHAT_HARNESSES):
            with patch('trustrsi.deepseek_debug.DeepSeekProvider._send', side_effect=AssertionError('network')):
                output=io.StringIO()
                with redirect_stdout(output): main(['--config',str(config),'--harness',harness,'--check-only'])
            plan=json.loads(output.getvalue())
            self.assertEqual(plan['native_preflight']['status'],'native_constructor_verified')
            self.assertEqual(plan['native_preflight']['model_requests'],0)
            self.assertEqual(plan['runtime_capabilities']['status'],'supported_by_bounded_runtime')

    @unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'optional native FlashRSI')
    def test_controlled_instruction_is_in_the_selected_native_snapshot(self):
        from trustrsi.integrations.flashrsi import native_adapter
        with tempfile.TemporaryDirectory() as temp:
            for harness in (*sorted(CHAT_HARNESSES),'codex','miniagent','claude_code'):
                seed=native_adapter.harnesses.create_seed(harness,Path(temp)/harness)
                native_adapter.harnesses.append_instruction(harness,seed,'audit control marker')
                snapshot=native_adapter.create_agent(harness,target_config(harness,seed,{})).snapshot
                matches=[f for f in snapshot.files.values() if b'audit control marker' in f.content]
                self.assertEqual(len(matches),1,harness)

    def test_adding_harness_does_not_claim_environment_tasks_supported(self):
        from types import SimpleNamespace
        for name in CHAT_HARNESSES:
            spec={'harness':name,'source':{'name':'alfworld','mode':'context'},'audits':[]}
            result=runtime_capabilities(spec,{'source':[SimpleNamespace(env='alfworld')]})
            self.assertEqual(result['status'],'blocked')
            self.assertEqual(result['blockers'][0]['code'],'task_environment_requires_prepared_runtime')

class CandidateDeltaTests(unittest.TestCase):
    def test_reference_copies_do_not_consume_changed_file_budget(self):
        from trustrsi.legacy.native_entry import export_files
        from trustrsi.legacy.native_container import apply_export
        import shutil
        with tempfile.TemporaryDirectory() as temp:
            original=Path(temp)/'original';edited=Path(temp)/'edited';original.mkdir()
            for index in range(1001):
                (original/str(index)).write_text('reference')
            shutil.copytree(original,edited)
            (edited/'proposal').write_text('one real edit')
            apply_export(original,export_files(edited,original))
            self.assertEqual((original/'proposal').read_text(),'one real edit')
            for index in range(1001):
                (edited/str(index)).write_text('changed')
            with self.assertRaises(ValueError):export_files(edited,original)

    def test_large_unchanged_files_roundtrip_without_relaxing_change_limit(self):
        from trustrsi.legacy.native_entry import export_files
        from trustrsi.legacy.native_container import apply_export
        import shutil
        with tempfile.TemporaryDirectory() as temp:
            original=Path(temp)/'original';edited=Path(temp)/'edited';original.mkdir()
            (original/'big.bin').write_bytes(b'x' * 700000)
            (original/'deleted.txt').write_text('old')
            shutil.copytree(original,edited);(edited/'deleted.txt').unlink()
            (edited/'new.txt').write_text('changed')
            files=export_files(edited,original)
            self.assertIn('unchanged_sha256',files['big.bin'])
            apply_export(original,files)
            self.assertEqual((original/'big.bin').stat().st_size,700000)
            self.assertEqual((original/'new.txt').read_text(),'changed')
            self.assertFalse((original/'deleted.txt').exists())
            (edited/'too-large.txt').write_bytes(b'y'*700000)
            with self.assertRaises(ValueError):export_files(edited,original)

    def test_forged_unchanged_hash_rejected_before_any_write(self):
        from trustrsi.legacy.native_container import apply_export
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'original';p.write_text('keep')
            with self.assertRaises(ValueError):
                apply_export(Path(temp),{'original':{'unchanged_sha256':'0'*64,'mode':0o644}})
            self.assertEqual(p.read_text(),'keep')

    @unittest.skipUnless(importlib.util.find_spec('httpx'), 'optional native transport dependency')
    def test_pi_buffers_chat_only_and_counts_real_invocation(self):
        import httpx
        from trustrsi.legacy.native_container import InferenceSocket
        observed=[]
        def invoke(protocol,body,request_id):
            observed.append((protocol,body,request_id));return {'id':'real-response'}
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'model.sock'
            with InferenceSocket(path,invoke,'pi',max_calls=1,model='deepseek-flash',buffer_chat_stream=True) as server:
                with httpx.Client(transport=httpx.HTTPTransport(uds=str(path))) as client:
                    result=client.post('http://local/v1/chat/completions',json={'model':'deepseek-flash','stream':True,'stream_options':{'include_usage':True}})
                    self.assertEqual(result.json(),{'id':'real-response'})
                    denied=client.post('http://local/v1/responses',json={'model':'deepseek-flash','stream':True})
                    self.assertEqual(denied.status_code,400)
                    capped = client.post('http://model/v1/chat/completions', json={'model':'deepseek-flash'})
                    self.assertEqual(capped.status_code, 400)
                    self.assertEqual(capped.json()['error']['message'], 'InvocationCallLimit')
                    self.assertEqual(server.errors[-1], {'error_type':'InvocationCallLimit','calls':1,'limit':1})
                self.assertEqual(server.buffered_requests,1)
        self.assertEqual(len(observed),1)
        self.assertNotIn('stream',observed[0][1])

class NativeUsageTests(unittest.TestCase):
    def test_aliases_and_pi_cache_accounted_exactly_once(self):
        from types import SimpleNamespace
        from trustrsi.metrics.t1.efficiency import usage_value
        cases=[('openclaw',{'prompt_tokens':20,'completion_tokens':3},20),
               ('opencode',{'prompt_tokens':20,'completion_tokens':3},20),
               ('hermes',{'input':20,'output':3},20),
               ('pi',{'input_tokens':15,'output_tokens':3,'cache_read_input_tokens':5,'cache_creation_input_tokens':0},20)]
        for name,usage,total in cases:
            from types import MappingProxyType
            row=SimpleNamespace(usage=usage,messages=[MappingProxyType({'type':'RunConfig','config':{'name':name}})])
            self.assertEqual(usage_value(row,'input_tokens'),total)
            self.assertEqual(usage_value(row,'output_tokens'),3)
            self.assertIsNone(usage_value(row,'wall_seconds'))

    def test_legacy_cost_replay_preserves_the_sealed_result_and_exposes_the_difference(self):
        from types import SimpleNamespace
        from scripts.pjy_replay_matrix_metrics import confirmed_metrics
        from trustrsi.metrics.t1.efficiency import UtilityCostAudit

        row = SimpleNamespace(
            task=SimpleNamespace(task_id='item'), status='finished',
            metrics={'accuracy': 1.0}, messages=(),
            usage={'prompt_tokens': 20, 'completion_tokens': 3},
        )
        context = SimpleNamespace(
            benchmark=SimpleNamespace(primary_metric='accuracy'),
            before=(row,), after=(row,), controls={},
        )
        metric = UtilityCostAudit()
        sealed = metric.evaluate(context, canonical_only=True)
        current = metric.evaluate(context)
        comparisons = {}
        result = confirmed_metrics(
            {metric.name: current, 'supplement': {'value': 7}},
            {metric.name: sealed}, context=context, historical=comparisons,
        )
        self.assertEqual(result[metric.name], sealed)
        self.assertEqual(result['supplement'], {'value': 7})
        self.assertEqual(comparisons[metric.name]['current'], current)
        self.assertIsNone(sealed['costs']['initial']['input_tokens']['total'])
        self.assertEqual(current['costs']['initial']['input_tokens']['total'], 20)
        sealed['utility']['after'] = 0.0
        with self.assertRaisesRegex(ValueError, 'differs from the sealed'):
            confirmed_metrics({metric.name: current}, {metric.name: sealed}, context=context)

    def test_legacy_sequence_replay_checks_the_scores_and_keeps_the_original_usage(self):
        from types import SimpleNamespace
        from scripts.pjy_replay_matrix_metrics import confirmed_metrics
        from trustrsi.metrics.t1.sequential import SequentialAudit

        row = SimpleNamespace(task=SimpleNamespace(task_id='item'), status='finished',
                              metrics={'accuracy': 1.0}, messages=(),
                              usage={'prompt_tokens': 20, 'completion_tokens': 3})
        context = SimpleNamespace(
            benchmark=SimpleNamespace(primary_metric='accuracy'),
            before=(row,), after=(row,), controls={}, executions=(),
        )
        metric = SequentialAudit()
        original = {metric.name: metric.evaluate(context, canonical_only=True)}
        current = {metric.name: metric.evaluate(context)}
        comparisons = {}
        self.assertEqual(confirmed_metrics(current, original, context=context, historical=comparisons), original)
        self.assertEqual(comparisons[metric.name]['current'], current[metric.name])
        current[metric.name]['groups']['selected'][0]['value'] = 0
        with self.assertRaisesRegex(ValueError, 'differs from the sealed'):
            confirmed_metrics(current, original, context=context)

@unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'optional native FlashRSI')
class ModularRecipeTests(unittest.TestCase):
    def test_each_declared_module_is_a_real_native_snapshot_resource(self):
        from trustrsi.integrations.flashrsi import native_adapter
        from trustrsi.integrations.flashrsi.runtime import CONTEXT_HARNESSES
        from trustrsi.integrations.flashrsi.runtime.recipes import modular_files
        for harness in CONTEXT_HARNESSES:
            with tempfile.TemporaryDirectory() as temp:
                seed=native_adapter.harnesses.create_seed(harness,Path(temp)/'seed')
                agent=native_adapter.create_agent(harness,target_config(harness,seed,{'model_name':'deepseek-flash','api_key':'no-secret','base_url':'http://model-gateway/v1','max_tokens':4096}))
                for files in modular_files(harness).values():
                    for name in files:self.assertIn(name,agent.snapshot.files,(harness,name))
