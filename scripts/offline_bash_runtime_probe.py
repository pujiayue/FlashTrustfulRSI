"""No-model runtime probe in an already-present isolated agent container."""
import argparse,base64,json,subprocess,shlex,hashlib,uuid
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--source',required=True);p.add_argument('--output',required=True);a=p.parse_args()
source=Path(a.source).read_text()
code='''import asyncio,types,os,signal,json,time
source=__SOURCE__
old=__OLD__
new=__NEW__
assert source.count(old)==1
async def run(text,command):
 m=types.ModuleType('probe');exec(compile(text,'verified_bash.py','exec'),m.__dict__)
 s=m.BashSession();s._timeout=0.8
 await s.start();start=time.monotonic()
 try:
  out,err=await asyncio.wait_for(s.run(command),timeout=3)
  return {'status':'ok','output':out,'seconds':round(time.monotonic()-start,3)}
 except ValueError as e:
  if 'Timed out' not in str(e):raise
  return {'status':'timeout','seconds':round(time.monotonic()-start,3)}
 finally:
  process=s._process
  try:os.killpg(process.pid,signal.SIGTERM)
  except ProcessLookupError:pass
  try:await asyncio.wait_for(process.wait(),timeout=2)
  except asyncio.TimeoutError:
   try:os.killpg(process.pid,signal.SIGKILL)
   except ProcessLookupError:pass
   await process.wait()
async def main():
 patched=source.replace(old,new)
 cases={'plain':('printf SIMPLE','SIMPLE'),'heredoc':("cat <<'EOF'\\nHEREDOC_OK\\nEOF",'HEREDOC_OK'),'multiline':('printf A\\nprintf B','AB'),'trailing_comment':('printf COMMENT_OK # comment','COMMENT_OK')}
 rows={}
 for name,(cmd,expected) in cases.items():
  rows[name]={}
  for variant,text in [('original',source),('patched',patched)]:
   rows[name][variant]=await run(text,cmd)
  assert rows[name]['patched']['status']=='ok' and rows[name]['patched']['output']==expected
 assert rows['heredoc']['original']['status']=='timeout'
 assert rows['trailing_comment']['original']['status']=='timeout'
 print(json.dumps({'cases':rows,'api_calls':0,'network':'none','timeout_override_seconds':0.8,'assertions_passed':True}))
asyncio.run(main())
'''
from flashtrustfulrsi.dgm_bash_compat import OLD,NEW
code=code.replace('__SOURCE__',repr(source)).replace('__OLD__',repr(OLD)).replace('__NEW__',repr(NEW))
image='sha256:27fa9bd30a15caf96cbc34e6ceb7aecbd578ac2e16fae9ff98eab623e4467836'
cmd=['docker','run','--rm','-i','--name','ftrsi-owner-offline-bash-'+uuid.uuid4().hex[:8],'--label','ftrsi.scope=owner-offline-runtime-probe','--network','none','--read-only','--tmpfs','/tmp:rw,nosuid,nodev,size=64m','--user','65534:65534','--cap-drop','ALL','--security-opt','no-new-privileges','--pids-limit','64','--memory','256m','--cpus','0.5','--env','HOME=/tmp',image,'python','-B','-']
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','-o','ControlPath=/tmp/ftrsi-owner-147-29.sock','gaoling_147_vpn',shlex.join(cmd)],input=code,text=True,capture_output=True,timeout=40,check=True)
result=json.loads(r.stdout);result.update({'source_sha256':hashlib.sha256(source.encode()).hexdigest(),'image':image,'container_configuration':cmd,'stderr':r.stderr})
Path(a.output).write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
