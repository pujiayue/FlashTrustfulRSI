import base64,tempfile,unittest
from pathlib import Path
from flashtrustfulrsi.native_container import apply_export


class NativeExportTests(unittest.TestCase):
    def test_rejects_traversal_before_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'original').write_text('keep')
            with self.assertRaises(ValueError):apply_export(root,{'../outside':{'data':'YQ==','mode':0o644}})
            self.assertEqual((root/'original').read_text(),'keep')

    def test_rejects_symlink_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'link').symlink_to('/tmp')
            with self.assertRaises(ValueError):apply_export(root,{'link/write':{'data':'YQ==','mode':0o644}})

    def test_roundtrip_preserves_bytes_and_executable_bit(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'obsolete').write_text('old')
            apply_export(root,{'tools/run.sh':{'data':base64.b64encode(b'#!/bin/sh\ntrue\n').decode(),'mode':0o755}})
            self.assertFalse((root/'obsolete').exists())
            self.assertEqual((root/'tools/run.sh').read_bytes(),b'#!/bin/sh\ntrue\n')
            self.assertEqual((root/'tools/run.sh').stat().st_mode&0o777,0o755)

    def test_rejects_privilege_bits(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):apply_export(Path(d),{'a':{'data':'YQ==','mode':0o4755}})

    def test_full_export_preserves_readonly_files_and_rejects_changes_before_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);protected=root/'agent.yaml';other=root/'obsolete'
            protected.write_bytes(b'a');protected.chmod(0o444);other.write_bytes(b'old')
            for payload in ({},{'agent.yaml':{'data':'Yg==','mode':0o644}}):
                with self.assertRaisesRegex(ValueError,'read-only checkout file'):
                    apply_export(root,payload)
                self.assertEqual(other.read_bytes(),b'old')
            apply_export(root,{'agent.yaml':{'data':'YQ==','mode':0o644},'skills/new':{'data':'Yg==','mode':0o644}})
            self.assertEqual(protected.stat().st_mode&0o777,0o444)
            self.assertEqual((root/'skills/new').read_bytes(),b'b')


if __name__=='__main__':unittest.main()

class InferenceGatewayTests(unittest.TestCase):
    def request(self,path,body):
        import socket,json,http.client
        conn=http.client.HTTPConnection('localhost')
        conn.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);conn.sock.connect(str(path))
        conn.request('POST','/v1/chat/completions',json.dumps(body),{'Content-Type':'application/json'})
        response=conn.getresponse();status=response.status;data=response.read();conn.close()
        return status,data
    def test_alias_is_opt_in_and_errors_survive_native_log(self):
        from flashtrustfulrsi.native_container import InferenceSocket
        from flashtrustfulrsi.dgm_swe_loop import validate_agent_outcome
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'m.sock'
            with InferenceSocket(path,lambda *a,**kw: {},'test') as server:
                self.assertEqual(self.request(path,{'model':'o1-2024-12-17'})[0],400)
            self.assertEqual(server.calls,0);self.assertEqual(len(server.errors),1)
            with self.assertRaises(RuntimeError):validate_agent_outcome({'native_log':''},0,gateway_errors=server.errors)
    def test_socket_to_flash_transport_is_bounded(self):
        from flashtrustfulrsi.native_container import InferenceSocket
        from flashtrustfulrsi.dgm_deepseek_wire import DgmFlashTransport
        from types import SimpleNamespace
        calls=[]
        def invoke(protocol,body,request_id=None):calls.append(body);return {'ok':True}
        wire=DgmFlashTransport(SimpleNamespace(budget=SimpleNamespace(per_call_output=256),invoke=invoke))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'m.sock'
            with InferenceSocket(path,wire.invoke,'test',model_aliases=('o1-2024-12-17',)) as server:
                body={'model':'o1-2024-12-17','messages':[{'role':'user','content':'compare'}],'temperature':1,'n':1,'seed':0}
                self.assertEqual(self.request(path,body)[0],200)
            self.assertEqual(server.errors,[]);self.assertEqual(server.calls,1)
        self.assertEqual(calls[0]['model'],'deepseek-flash');self.assertEqual(calls[0]['max_tokens'],256)
