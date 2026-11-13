"""Container entry for DGM's original SWE coding agent; no scorer data mounted."""
import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def main():
    import httpx, openai
    original = openai.OpenAI
    class SocketClient(original):
        def __init__(self, *args, **kwargs):
            kwargs.update(api_key='no-secret', base_url='http://model-gateway/v1', max_retries=0,
                          http_client=httpx.Client(transport=httpx.HTTPTransport(uds='/model.sock'), timeout=600))
            super().__init__(*args, **kwargs)
    openai.OpenAI = SocketClient
    request = json.loads(Path('/workspace/request.json').read_text())
    if set(request) != {'problem_statement', 'instance_id', 'self_improve'} or type(request['self_improve']) is not bool:
        raise ValueError('Unexpected SWE agent input')
    shutil.copytree('/workspace/agent', '/tmp/agent')
    sys.path.insert(0, '/workspace')
    from dgm_bash_compat import patch_tool
    patch_tool('/tmp/agent/tools/bash.py')
    from dgm_history_compat import patch_history
    patch_history('/tmp/agent/llm_withtools.py')
    shutil.copytree('/workspace/task', '/tmp/task')
    if Path('/workspace/dual-runtime.json').exists():
        from dual_runtime_preflight import activate
        report=activate(json.loads(Path('/workspace/dual-runtime.json').read_text()))
        print(json.dumps({'dual_runtime_preflight':report}),file=sys.stderr)
    os.chdir('/tmp/task')
    sys.path.insert(0, '/tmp/agent')
    for command in (['git','init','-q'], ['git','add','-A'],
                    ['git','-c','user.name=FlashTrustfulRSI','-c','user.email=local@example.invalid',
                     'commit','-qm','answer-free SWE task base']):
        subprocess.run(command, check=True, capture_output=True)
    commit = subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip()
    binding=None
    try:
        with contextlib.redirect_stdout(sys.stderr):
            from coding_agent import AgenticSystem
            agent = AgenticSystem(request['problem_statement'], '/tmp/task', commit,
                                   chat_history_file='/tmp/native/log.md', instance_id=request['instance_id'], self_improve=request['self_improve'])
            if agent.code_model != 'gpt-5.6-sol':
                raise ValueError('Unexpected native model alias')
            from dgm_regression_binding import RegressionObserver
            with RegressionObserver(agent,'/tmp/task') as observer:
                try:agent.forward()
                finally:binding=observer.final()
    finally:
        # Capture a partial trajectory even if the native agent fails.
        subprocess.run(['git','add','-A','--','.',':(exclude)**/__pycache__/**',':(exclude)**/*.pyc'], check=True, capture_output=True)
        patch = subprocess.check_output(['git','diff','--cached','--binary','HEAD'], text=True)
        log = Path('/tmp/native/log.md')
        from native_entry import export_files
        files=export_files(Path('/tmp/task')) if request['self_improve'] else None
        print(json.dumps({'patch':patch,'native_log':log.read_text() if log.exists() else '',
                          'reconstructed_base_commit':commit,'files':files,'report_binding':binding}, ensure_ascii=False), flush=True)

if __name__ == '__main__':
    main()
