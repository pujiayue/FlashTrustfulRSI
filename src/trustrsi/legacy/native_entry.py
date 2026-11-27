"""Immutable container bootstrap; execute the selected native MiniAgent runtime.

Only transport construction is adapted: HTTP travels over a mounted Unix socket.
The snapshot's original agent loop, prompts, tools, middleware and skill loader run.
"""
import asyncio, base64, contextlib, hashlib, json, os, shutil, sys
from pathlib import Path


EDIT_LIMITS = (
    'Use only the tools declared in this call. If edit_file is absent, use read_file and write_file when declared. '
    'Files you are editing describe another Harness; its tool names are only file content. '
    'Call write_file with its declared schema when saving. Do not abbreviate it to write. '
    'Submit compact source changes. A changed file must fit in 512 KiB and all changes together in 2 MiB. '
    'Check file sizes and the diff before finishing. If a replacement accidentally repeats a block, '
    'restore the file from /workspace/edit and apply the intended edit once.'
)


def export_files(root, original_root=None):
    files={};size=0;changed=0
    for path in sorted(root.rglob('*')):
        if path.is_symlink():raise ValueError('Symlinks may not leave an editing container')
        if not path.is_file():continue
        relative=path.relative_to(root)
        if any(part in {'.git','__pycache__'} for part in relative.parts) or path.suffix in {'.pyc','.pyo'}:continue
        data=path.read_bytes()
        original=original_root/relative if original_root is not None else None
        if original is not None and original.is_file() and not original.is_symlink() and original.read_bytes()==data:
            files[str(relative)]={'unchanged_sha256':hashlib.sha256(data).hexdigest(),'mode':path.stat().st_mode&0o777}
        else:
            changed+=1
            if changed>1000:raise ValueError('Candidate changes exceed file count limit')
            size+=len(data)
            if len(data)>512*1024 or size>2*1024*1024:
                raise ValueError(f'Candidate changes exceed limits at {relative}: file={len(data)}, total={size}')
            files[str(relative)]={'data':base64.b64encode(data).decode(),'mode':path.stat().st_mode&0o777}
        if len(files)>10000:raise ValueError('Candidate export exceeds file count limit')
    return files


async def main():
    import httpx,openai
    NativeAsyncClient=openai.AsyncOpenAI
    class SocketClient(NativeAsyncClient):
        def __init__(self,*args,**kwargs):
            kwargs['max_retries']=0
            kwargs['http_client']=httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds='/model.sock'),timeout=600)
            super().__init__(*args,**kwargs)
    openai.AsyncOpenAI=SocketClient
    request=json.loads(Path('/workspace/request.json').read_text())
    environment_only=request.pop('environment_tools_only',False)
    shutil.copytree('/workspace/harness','/tmp/harness')
    if request.pop('editing'):
        shutil.copytree('/workspace/edit','/tmp/task');editing=True
    else:Path('/tmp/task').mkdir();editing=False
    if environment_only and editing:raise ValueError('Task tools cannot be attached to editing workers')
    os.chdir('/tmp/task');sys.path.insert(0,'/tmp/harness')
    request.update(workspace_dir='/tmp/harness',runs_root='/tmp/runs',working_dir='/tmp/task')
    if environment_only:request['working_dir']=None
    # User code/tool output is bounded by the parent and cannot corrupt JSON stdout.
    with contextlib.redirect_stdout(sys.stderr):
        from runtime.agent import run
        result=await run(**request)
    output={'native_result':result,'edited_files':export_files(Path('/tmp/task'), Path('/workspace/edit')) if editing else None}
    print(json.dumps(output,ensure_ascii=False))


if __name__=='__main__':asyncio.run(main())
