"""Container-only opt-in environment preflight after task checkout is copied.

No model calls, package installation, tests, source changes or host fallback.
The chosen donor supplies real packages and its full CPython interpreter.
"""
import json,os,subprocess,sys
from pathlib import Path
from dual_runtime import CONTROLLER,TASK,task_environment,validate
TASK_CHECK = r'''
import json,sys,importlib,importlib.metadata as metadata
from pathlib import Path
assert sys.version_info[:2]==(3,9), 'Task interpreter must be Python3.9'
source=Path('/tmp/task/src').resolve(strict=True)
assert str(source)=='/tmp/task/src', 'Task source cannot be a symlink'
pkg=importlib.import_module('marshmallow')
origin=Path(pkg.__file__).resolve(strict=True)
assert source in origin.parents, 'Task import did not resolve inside current checkout: '+str(origin)
versions={name:metadata.version(name) for name in ('pytest','simplejson','pytz')}
assert versions=={'pytest':'8.3.5','simplejson':'3.20.1','pytz':'2025.2'}, versions
import simplejson,pytz,pytest
print(json.dumps({'task_python':sys.executable,'task_version':list(sys.version_info[:3]),
                 'task_module':str(origin),'packages':versions}))
'''

def activate(config):
    validate(config)
    if sys.version_info[:2]!=(3,12) or Path(sys.executable).resolve()!=Path(CONTROLLER).resolve():
        raise RuntimeError('Controller must be fixed absolute Python3.12')
    source=Path('/tmp/task/src')
    if not source.is_dir() or source.resolve()!=source:
        raise RuntimeError('Current task src directory required; no donor fallback')
    env=dict(os.environ);env.update(task_environment(config))
    env.pop('PYTHONHOME',None)
    result=subprocess.run([TASK,'-B','-c',TASK_CHECK],env=env,cwd='/tmp/task',
                          text=True,capture_output=True,timeout=30)
    if result.returncode:raise RuntimeError('Real task runtime preflight failed: '+result.stderr[-2000:])
    report=json.loads(result.stdout)
    os.environ.pop('PYTHONHOME',None);os.environ.update(task_environment(config))
    return report

if __name__=='__main__':
    print(json.dumps(activate(json.loads(Path('/workspace/dual-runtime.json').read_text())),indent=2))
