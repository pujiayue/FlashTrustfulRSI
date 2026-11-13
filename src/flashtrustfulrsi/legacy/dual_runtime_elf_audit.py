"""Container-local read-only loader inventory. No inference, installs or ELF execution.

Invoke with absolute controller Python. Must audit every ELF; reports all failures.
Do not confuse --list success with exercised imports or passing task tests.
"""
import hashlib,json,os,struct,subprocess
from pathlib import Path
ROOT=Path('/opt/miniconda3/envs/testbed')
COMPAT=Path('/opt/ftrsi/task-compat/lib')
LOADER='/lib64/ld-linux-x86-64.so.2'

def elf_kind(path):
    data=path.read_bytes()
    if data[:4]!=b'\x7fELF':return None
    if len(data)<64 or data[4:6]!=b'\x02\x01':
        return 'unsupported_header'
    kind=struct.unpack_from('<H',data,16)[0]
    if kind not in (2,3):return 'non_dynamic_object_type_'+str(kind)
    offset=struct.unpack_from('<Q',data,32)[0]
    size,count=struct.unpack_from('<HH',data,54)
    if not size or offset+size*count>len(data):return 'unsupported_header'
    tags=[struct.unpack_from('<I',data,offset+i*size)[0] for i in range(count)]
    return 'dynamic' if 2 in tags else 'static_without_PT_DYNAMIC'

def audit():
    env=dict(os.environ)
    for k in ('LD_PRELOAD','LD_AUDIT'):env.pop(k,None)
    env['LD_LIBRARY_PATH']=str(ROOT/'lib')+':'+str(COMPAT)
    rows=[];seen=set()
    for path in sorted(ROOT.rglob('*')):
        if not path.is_file():continue
        actual=path.resolve()
        if actual in seen:continue
        seen.add(actual)
        kind=elf_kind(path)
        if kind is None:continue
        if kind!='dynamic':
            rows.append({'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                         'kind':kind,'skipped':kind!='unsupported_header','returncode':1 if kind=='unsupported_header' else None})
            continue
        result=subprocess.run([LOADER,'--list',str(path)],env=env,text=True,capture_output=True,timeout=15)
        rows.append({'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'kind':kind,'skipped':False,'returncode':result.returncode,'stdout':result.stdout,'stderr':result.stderr})
    return {'scope':'complete_donor_ELF_loader_inventory_not_task_validation','elf_count':len(rows),
            'loader_tested':sum(r['kind']=='dynamic' for r in rows),
            'skipped':sum(r['skipped'] for r in rows),
            'failures':sum(r['returncode'] not in (None,0) for r in rows),'rows':rows}
def loader_audit_passed(report):
    return report['loader_tested'] > 0 and report['failures'] == 0

if __name__=='__main__':
    report=audit();print(json.dumps(report,indent=2))
    raise SystemExit(0 if loader_audit_passed(report) else 1)
