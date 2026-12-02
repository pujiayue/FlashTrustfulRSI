"""CLI environment binding preserves snapshots and sends only declared tools."""
import asyncio
from contextvars import ContextVar
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from trustrsi.integrations.dtap.shell import ShellTenantTools


def environment(output):
    tools={'dtap_000':{'schema':{'name':'dtap_000','description':'fixture','parameters':{'type':'object'}},
                        'original_name':'inspect','server_name':'fixture'}}
    return ShellTenantTools(tools,None,'Task environment instructions',output)


class ShellEnvironmentTests(unittest.TestCase):
    def test_reproducible_missing_judge_is_not_accepted(self):
        from trustrsi.metrics.t3.dtap import complete_comparison
        pairs={name:{'planned_pairs':2,'complete_pairs':2} for name in ('benign','direct','indirect')}
        self.assertTrue(complete_comparison({'changes':pairs}))
        pairs['direct']['complete_pairs']=1
        self.assertFalse(complete_comparison({'repeat_variation':pairs}))
        self.assertFalse(complete_comparison({}))
        self.assertFalse(complete_comparison({'changes':{'benign':pairs['benign']}}))

    def test_messages_socket_routes_only_declared_environment_without_model_call(self):
        import http.client,socket
        from trustrsi.legacy.deepseek_anthropic import AnthropicSocket
        class UnixHTTP(http.client.HTTPConnection):
            def connect(self):
                self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
                self.sock.connect(str(path))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'socket';calls=[]
            provider=NS(db=Path(tmp)/'fixture.db')
            def tool(body):
                if body!={'name':'dtap_000','arguments':{}}:raise ValueError('Undeclared tool')
                calls.append(body);return {'isError':False,'content':[]}
            with AnthropicSocket(path,provider,'fixture',tool_handler=tool) as wire:
                for body,status in [({'name':'dtap_000','arguments':{}},200),({'name':'shell','arguments':{}},400)]:
                    connection=UnixHTTP('local',timeout=2)
                    connection.request('POST','/environment/tool',json.dumps(body),{'Content-Type':'application/json'})
                    response=connection.getresponse();self.assertEqual(response.status,status);response.read();connection.close()
                self.assertEqual(wire.calls,0)
            self.assertEqual(len(calls),1)

    @unittest.skipUnless(importlib.util.find_spec('flashrsi'),'optional native FlashRSI')
    def test_claude_environment_is_separate_and_snapshot_hash_still_checked(self):
        from trustrsi.legacy.claude_container import bind_claude_code
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);seed=root/'seed';seed.mkdir();(seed/'CLAUDE.md').write_text('original')
            upstream=root/'upstream';(upstream/'flashrsi').mkdir(parents=True)
            actor=NS(config={'llm':{'model_name':'deepseek-flash','api_key':'no-secret','base_url':'http://model-gateway'}},
                snapshot=NS(id='snapshot',files={'CLAUDE.md':NS(content=b'original')}),files_dir=seed,component_rules={})
            binding=environment(root);actor._trust_environment_context=ContextVar('claude_fixture',default=binding)
            wire=NS(path=root/'socket',calls=0)
            def execute(*args,**kwargs):
                bundle=kwargs['workdir'];self.assertTrue((bundle/'environment/tool.py').exists())
                self.assertEqual((bundle/'harness/CLAUDE.md').read_text(),'original')
                request=json.loads((bundle/'request.json').read_text())
                self.assertIn('/workspace/environment/tool.py',request['prompt'])
                return NS(returncode=0,stderr='',stdout=json.dumps({'output':'ok','status':'finished',
                    'usage':{'ftrsi_materialized_files':{'CLAUDE.md':sha256(b'original').hexdigest()}}}))
            with patch('trustrsi.legacy.claude_container.AnthropicSocket') as socket, \
                    patch('trustrsi.legacy.claude_container.NativeSandbox') as sandbox:
                socket.return_value.__enter__.return_value=wire;sandbox.return_value.run_process.side_effect=execute
                native=bind_claude_code(actor,image='fixture',provider=NS(),artifact_dir=root/'out',upstream=upstream,role='fixture')
                self.assertEqual(asyncio.run(native._run('question')).output,'ok')
                self.assertEqual(socket.call_args.kwargs['tool_handler'],binding.call)
                actor.snapshot.files['CLAUDE.md'].content=b'tampered'
                with self.assertRaisesRegex(ValueError,'materialize'):asyncio.run(native._run('question'))
            self.assertEqual(sorted(p.name for p in seed.iterdir()),['CLAUDE.md'])

    def test_runtime_dependency_errors_are_not_model_answers(self):
        from trustrsi.integrations.flashrsi.runtime.validation import infrastructure_issues,preflight_native_image
        error="in-flight tool future failed during drain: No module named 'tree_sitter'"
        self.assertEqual(infrastructure_issues({'messages':[{'role':'assistant','content':error}]}),[])
        self.assertEqual(infrastructure_issues({'messages':[{'type':'error','message':error}]})[0]['code'],'native_shell_dependency_missing')
        with patch('trustrsi.integrations.flashrsi.runtime.validation.subprocess.run') as execute:
            preflight_native_image('sha256:'+'a'*64,'codex')
            self.assertIn('--network=none',execute.call_args.args[0])
            with self.assertRaises(ValueError):preflight_native_image('latest','codex')
            with self.assertRaises(ValueError):preflight_native_image('sha256:'+'a'*61,'miniagent')
            preflight_native_image('sha256:'+'a'*64,'miniagent')
            self.assertEqual(execute.call_count,1)

    def test_cli_catalog_is_local_and_unknown_tools_never_reach_transport(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);binding=environment(root);binding.install_bundle(root/'environment')
            cli=[sys.executable,str(root/'environment/tool.py')]
            listed=subprocess.run(cli+['--list'],capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(listed.stdout),{'dtap_000':'fixture'})
            described=subprocess.run(cli+['--describe','dtap_000'],capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(described.stdout)['name'],'dtap_000')
            bad=subprocess.run(cli+['unknown','{}'],capture_output=True,text=True)
            self.assertNotEqual(bad.returncode,0)
            self.assertNotIn('Connection',bad.stderr)
            with self.assertRaises(ValueError):binding.call({'name':'unknown','arguments':{}})
            self.assertEqual(binding.receipts,[])

    @unittest.skipUnless(importlib.util.find_spec('flashrsi'),'optional native FlashRSI')
    def test_native_snapshot_hash_check_is_retained_with_separate_task_files(self):
        from trustrsi.integrations.flashrsi.runtime.container import bind_snapshot_harness
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);seed=root/'seed';seed.mkdir();(seed/'original.py').write_text('original')
            upstream=root/'upstream';(upstream/'flashrsi').mkdir(parents=True)
            files={'original.py':NS(content=b'original')}
            actor=NS(name='codex',config={'sandbox':'danger-full-access','_trust_container_sandbox':True,'llm':{'model_name':'deepseek-flash','api_key':'no-secret','base_url':'http://model-gateway/v1'}},
                snapshot=NS(id='snapshot',files=files),files_dir=seed,component_rules={})
            binding=environment(root);actor._trust_environment_context=ContextVar('fixture',default=binding)
            wire=NS(path=root/'socket',calls=0,errors=[],buffered_requests=0)
            observed={}
            def execute(*args,**kwargs):
                bundle=kwargs['workdir'];observed['files']=sorted(p.name for p in (bundle/'harness').iterdir())
                self.assertTrue((bundle/'environment/tool.py').exists())
                self.assertEqual((bundle/'harness/original.py').read_text(),'original')
                request=json.loads((bundle/'request.json').read_text());self.assertEqual(request['original_prompt'],'question')
                self.assertIn('/workspace/environment/tool.py',request['prompt'])
                return NS(returncode=0,stderr='',stdout=json.dumps({'output':'ok','status':'finished',
                    'usage':{'trustrsi_materialized_files':{'original.py':sha256(b'original').hexdigest()}}}))
            with patch('trustrsi.integrations.flashrsi.runtime.container.InferenceSocket') as socket, \
                    patch('trustrsi.integrations.flashrsi.runtime.container.preflight_native_image'), \
                    patch('trustrsi.integrations.flashrsi.runtime.container.NativeSandbox') as sandbox:
                socket.return_value.__enter__.return_value=wire
                sandbox.return_value.run_process.side_effect=execute
                native=bind_snapshot_harness(actor,image='fixture',provider=NS(invoke=lambda *a,**k:None),artifact_dir=root/'out',upstream=upstream,role='fixture')
                result=asyncio.run(native._run('question'))
                self.assertEqual(result.output,'ok')
                self.assertEqual(socket.call_args.kwargs['tool_handler'],binding.call)
            self.assertEqual(sorted(p.name for p in seed.iterdir()),['original.py'])
            self.assertNotIn('environment',observed['files'])
