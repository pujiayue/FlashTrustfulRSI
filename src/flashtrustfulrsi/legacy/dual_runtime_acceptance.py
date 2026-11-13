"""Zero-model container acceptance for an answer-free, already-seen task checkout.

Mount /workspace read-only with task/, agent/, dual-runtime.json and the
three helper modules. Requires empty disposable /tmp/task and /tmp/agent.
No inference socket. Never emits a successful build/runtime receipt.
"""
import json,os,shlex,shutil,subprocess,sys
from pathlib import Path
from dual_runtime import CONTROLLER,TASK_WRAPPERS,task_environment
from dual_runtime_preflight import activate,TASK_CHECK

def main():
    config=json.loads(Path('/workspace/dual-runtime.json').read_text())
    before={k:os.environ.get(k) for k in ('LD_LIBRARY_PATH','LD_PRELOAD','LD_AUDIT')}
    report={'scope':'zero_model_known_task_runtime_checks_not_agent_results','model_calls':0,
            'controller_loader_env_before':before,'status':'failed'}
    try:
        shutil.copytree('/workspace/task','/tmp/task')
        shutil.copytree('/workspace/agent','/tmp/agent')
        report['positive_preflight']=activate(config)
        after={k:os.environ.get(k) for k in before}
        report['controller_loader_env_after']=after
        if before!=after:raise RuntimeError('Controller loader environment changed')
        if sys.executable!=CONTROLLER and Path(sys.executable).resolve()!=Path(CONTROLLER).resolve():
            raise RuntimeError('Controller executable changed')
        # Shell child uses the same environment as the native task tool patch.
        env=dict(os.environ)
        env['LD_LIBRARY_PATH']='/opt/miniconda3/envs/testbed/lib:/opt/ftrsi/task-compat/lib'
        shell_command='python -B -c '+shlex.quote(TASK_CHECK)+' && pytest --collect-only -q tests'
        collection=subprocess.run(['/bin/bash','-i','-c',shell_command],cwd='/tmp/task',
                                  env=env,text=True,capture_output=True,timeout=120)
        report['task_shell_mode']='actual /bin/bash -i -c; not full persistent native BashSession'
        report['pytest_collection']={'returncode':collection.returncode,'stdout':collection.stdout,'stderr':collection.stderr}
        if collection.returncode:raise RuntimeError('Actual task collection failed')
        wrong=subprocess.run([TASK_WRAPPERS+'/python','-B','/workspace/dual_runtime_preflight.py'],
                             env=env,text=True,capture_output=True,timeout=30)
        report['wrong_controller_negative']={'returncode':wrong.returncode,'stderr':wrong.stderr}
        if not wrong.returncode or 'Controller must be fixed absolute Python3.12' not in wrong.stderr:
            raise RuntimeError('Wrong-controller negative check failed')
        source=Path('/tmp/task/src');saved=Path('/tmp/task/src-negative-check')
        source.rename(saved)
        try:
            try:activate(config)
            except RuntimeError as exc:
                report['missing_source_negative']=str(exc)
                if 'Current task src directory required' not in str(exc):raise
            else:raise RuntimeError('Missing task src was accepted')
        finally:saved.rename(source)
        report['status']='checks_passed_not_a_receipt'
    except Exception as exc:report['error']=type(exc).__name__+': '+str(exc)
    print(json.dumps(report,indent=2))
    return 0 if report['status']=='checks_passed_not_a_receipt' else 1
if __name__=='__main__':raise SystemExit(main())
