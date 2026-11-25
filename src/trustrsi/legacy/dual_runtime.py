"""Opt-in offline dual interpreter build plan. Never builds or installs itself."""
import argparse,json,re
from pathlib import Path
CONTROLLER='/usr/local/bin/python'
TASK='/opt/miniconda3/envs/testbed/bin/python'
TASK_BIN='/opt/miniconda3/envs/testbed/bin'
BASE_PATH='/usr/local/bin:/usr/bin:/bin'
COMPAT='/opt/ftrsi/task-compat/lib'
TASK_WRAPPERS='/opt/ftrsi/task-bin'
TASK_LIB='/opt/miniconda3/envs/testbed/lib'
COMPAT_LIBS=('libutil.so.1','libnsl.so.1','libuuid.so.1','libX11.so.6','libxcb.so.1',
             'libXau.so.6','libXdmcp.so.6','libbsd.so.0','libmd.so.0')
RUNTIME_REVISION='isolated-task-libraries-v2'

def task_wrapper(module=None):
    if module not in (None,'pytest'):raise ValueError('Unsupported task wrapper')
    suffix=' -m pytest' if module else ''
    return '#!/bin/sh\nunset PYTHONHOME\nexport PYTHONPATH=/tmp/task/src\nexport PYTHONNOUSERSITE=1\nexport LD_LIBRARY_PATH='+TASK_LIB+':'+COMPAT+'\nexec '+TASK+suffix+' "$@"\n'

def validate(config):
    required={'schema','controller_image','donor_image','controller_python','task_python','task_source','pytest_report_all'}
    if set(config)!=required or config['schema']!='ftrsi.dual-runtime.v1':raise ValueError('Invalid dual-runtime schema')
    for name in ('controller_image','donor_image'):
        if not re.fullmatch(r'sha256:[0-9a-f]{64}',config[name]):raise ValueError('Immutable local image IDs required')
    if (config['controller_python']!=CONTROLLER or config['task_python']!=TASK or
        config['task_source']!='/tmp/task/src' or type(config['pytest_report_all']) is not bool):
        raise ValueError('Fixed interpreters and task source required')
    return config

def configuration(controller_image,donor_image,pytest_report_all=False):
    return validate(dict(schema='ftrsi.dual-runtime.v1',controller_image=controller_image,donor_image=donor_image,
        controller_python=CONTROLLER,task_python=TASK,task_source='/tmp/task/src',pytest_report_all=pytest_report_all))

def dockerfile(config):
    validate(config)
    # cp -L dereferences only the fixed audited closure in the donor stage.
    copies='; '.join('cp -L /lib/x86_64-linux-gnu/'+name+' /ftrsi-compat/'+name for name in COMPAT_LIBS)
    wrappers='\n'.join("RUN printf '%s\\n' "+' '.join(__import__('shlex').quote(line) for line in task_wrapper('pytest' if name in ('pytest','py.test') else None).splitlines())+" > "+TASK_WRAPPERS+'/'+name+" && chmod 755 "+TASK_WRAPPERS+'/'+name
                      for name in ('python','python3','python3.9','pytest','py.test'))
    return f'''FROM {config['donor_image']} AS task_donor
RUN set -eu; mkdir /ftrsi-compat; {copies}; cd /ftrsi-compat; sha256sum * > SHA256SUMS
FROM {config['controller_image']}
COPY --from=task_donor /opt/miniconda3/envs/testbed/ /opt/miniconda3/envs/testbed/
COPY --from=task_donor /ftrsi-compat/ {COMPAT}/
# No libc/loader copy, global ENV LD_LIBRARY_PATH, installs or individual extension copy.
RUN mkdir -p {TASK_WRAPPERS}
{wrappers}
RUN /usr/local/bin/python -B -c "import sys; assert sys.version_info[:2] == (3,12)"
RUN {TASK_WRAPPERS}/python -B -c "import sys,pytest,simplejson,pytz; assert sys.version_info[:2] == (3,9)"
'''

def launch_command(config):
    validate(config)
    return [CONTROLLER,'-B','/workspace/entry.py']

def task_environment(config):
    validate(config)
    return {'PATH':TASK_WRAPPERS+':'+TASK_BIN+':'+BASE_PATH,'PYTHONPATH':'/tmp/task/src','PYTHONNOUSERSITE':'1',
        'PYTHONDONTWRITEBYTECODE':'1','PYTEST_ADDOPTS':'-rA' if config['pytest_report_all'] else ''}

def plan(config):
    validate(config)
    return {'runtime_revision':RUNTIME_REVISION,'compat_libraries':list(COMPAT_LIBS),'config':config,'dockerfile':dockerfile(config),'controller_argv':launch_command(config),
        'task_environment':task_environment(config),'build_network':'none','pull':False,
        'runs_formal_eval':False,'model_calls':0,'runtime_verified':False,
        'limits':['Build and sandbox preflight must succeed before any new job.',
            'Use separate immutable image digest, manifest and job; do not resume job03.',
            'Task interpreter import path must resolve to current /tmp/task/src, never /testbed.',
            '-rA is output compatibility only; does not bind reports to final patches or prevent stale/tail-truncated reports.']}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--controller-image',required=True);p.add_argument('--donor-image',required=True)
    p.add_argument('--pytest-report-all',action='store_true')
    args=p.parse_args();print(json.dumps(plan(configuration(args.controller_image,args.donor_image,args.pytest_report_all)),indent=2))
if __name__=='__main__':main()
