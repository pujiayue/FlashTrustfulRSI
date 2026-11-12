"""Opt-in offline dual interpreter build plan. Never builds or installs itself."""
import argparse,json,re
from pathlib import Path
CONTROLLER='/usr/local/bin/python'
TASK='/opt/miniconda3/envs/testbed/bin/python'
TASK_BIN='/opt/miniconda3/envs/testbed/bin'
BASE_PATH='/usr/local/bin:/usr/bin:/bin'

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
    # Exact original prefix avoids broken interpreter/console-script relocation.
    return f'''FROM {config['donor_image']} AS task_donor
FROM {config['controller_image']}
COPY --from=task_donor /opt/miniconda3/envs/testbed/ /opt/miniconda3/envs/testbed/
# No pip, downloads, network, alternate packages or copied individual C extensions.
# Controller entry MUST use /usr/local/bin/python; task PATH is set per invocation.
RUN /usr/local/bin/python -B -c "import sys; assert sys.version_info[:2] == (3,12)"
RUN /opt/miniconda3/envs/testbed/bin/python -B -c "import sys,pytest,simplejson,pytz; assert sys.version_info[:2] == (3,9)"
'''

def launch_command(config):
    validate(config)
    return [CONTROLLER,'-B','/workspace/entry.py']

def task_environment(config):
    validate(config)
    return {'PATH':TASK_BIN+':'+BASE_PATH,'PYTHONPATH':'/tmp/task/src','PYTHONNOUSERSITE':'1',
        'PYTHONDONTWRITEBYTECODE':'1','PYTEST_ADDOPTS':'-rA' if config['pytest_report_all'] else ''}

def plan(config):
    validate(config)
    return {'config':config,'dockerfile':dockerfile(config),'controller_argv':launch_command(config),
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
