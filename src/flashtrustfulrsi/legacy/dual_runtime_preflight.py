"""Container-only opt-in environment preflight after task checkout is copied.

No model calls, package installation, tests or host fallback.
Only the disposable task Bash-tool environment site is patched and recorded.
The chosen donor supplies real packages and its full CPython interpreter.
"""
import hashlib,json,os,subprocess,sys
from pathlib import Path
from dual_runtime import CONTROLLER,TASK,TASK_WRAPPERS,TASK_LIB,COMPAT,task_environment,validate
TASK_CHECK = r'''
import json,sys,os,subprocess,importlib,importlib.metadata as metadata
from pathlib import Path
assert sys.version_info[:2]==(3,9), 'Task interpreter must be Python3.9'
assert os.environ.get('LD_LIBRARY_PATH')=='/opt/miniconda3/envs/testbed/lib:/opt/ftrsi/task-compat/lib'
child=subprocess.check_output(['python','-B','-c','import sys,os,json;print(json.dumps([list(sys.version_info[:2]),os.environ.get("LD_LIBRARY_PATH")]))'],text=True)
assert json.loads(child)==[[3,9],os.environ['LD_LIBRARY_PATH']], 'Task child environment mismatch'
source=Path('/tmp/task/src').resolve(strict=True)
assert str(source)=='/tmp/task/src', 'Task source cannot be a symlink'
pkg=importlib.import_module('marshmallow')
origin=Path(pkg.__file__).resolve(strict=True)
assert source in origin.parents, 'Task import did not resolve inside current checkout: '+str(origin)
versions={name:metadata.version(name) for name in ('pytest','simplejson','pytz')}
assert versions=={'pytest':'8.3.5','simplejson':'3.20.1','pytz':'2025.2'}, versions
import simplejson,pytz,pytest
print(json.dumps({'task_python':sys.executable,'task_version':list(sys.version_info[:3]),
                 'task_module':str(origin),'packages':versions,'task_library_path':os.environ['LD_LIBRARY_PATH'],'child_environment_verified':True}))
'''

def patch_task_shell(path):
    """Only the ephemeral native task-shell child receives task loader paths."""
    path=Path(path);original=path.read_text()
    old='env=os.environ.copy()  # Ensures inheritance of the current environment'
    if original.count(old)!=1 or original.count('asyncio.create_subprocess_shell(')!=1:
        raise ValueError('Unsupported task shell environment; refuse silent patch')
    new='env=dict(os.environ, LD_LIBRARY_PATH='+repr(TASK_LIB+':'+COMPAT)+')  # task child only'
    updated=original.replace(old,new);path.write_text(updated)
    return {'before_sha256':hashlib.sha256(original.encode()).hexdigest(),
            'after_sha256':hashlib.sha256(updated.encode()).hexdigest()}

def activate(config):
    validate(config)
    if sys.version_info[:2]!=(3,12) or Path(sys.executable).resolve()!=Path(CONTROLLER).resolve():
        raise RuntimeError('Controller must be fixed absolute Python3.12')
    source=Path('/tmp/task/src')
    if not source.is_dir() or source.resolve()!=source:
        raise RuntimeError('Current task src directory required; no donor fallback')
    env=dict(os.environ);env.update(task_environment(config))
    env.pop('PYTHONHOME',None)
    for key in ('LD_LIBRARY_PATH','LD_PRELOAD','LD_AUDIT'):env.pop(key,None)
    result=subprocess.run([TASK_WRAPPERS+'/python','-B','-c',TASK_CHECK],env=env,cwd='/tmp/task',
                          text=True,capture_output=True,timeout=30)
    if result.returncode:raise RuntimeError('Real task runtime preflight failed: '+result.stderr[-2000:])
    report=json.loads(result.stdout)
    report['task_shell_environment_patch']=patch_task_shell('/tmp/agent/tools/bash.py')
    os.environ.pop('PYTHONHOME',None);os.environ.update(task_environment(config))
    return report

if __name__=='__main__':
    print(json.dumps(activate(json.loads(Path('/workspace/dual-runtime.json').read_text())),indent=2))
