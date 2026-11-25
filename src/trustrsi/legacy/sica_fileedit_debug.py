"""Native SICA file-editing development transfer, with an independent scorer.

Uses an explicit bounded public Git history, never a hidden corpus download.
This does not rerun meta-improvement or constitute a formal benchmark run.
"""
import argparse
import base64
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

from .deepseek_debug import DebugBudget, MODEL, CHAT_URL
from .dgm_swe_loop import (DGM_APPROVED_SCOPE_ROOT, DGM_CASH_SCOPE_SUBDIR,
                           DGM_CASH_SCOPE_ID, DGM_PRIOR_LEDGER_SHA256, selected_cash_scope)
from .native_container import InferenceSocket, NativeSandbox
from .original_container import files_sha
from .provider import write_json
from .sandbox import DockerSandbox
from .sica_deepseek_debug import SicaFlashAdapter

BUDGET = DebugBudget(requests=120, input_tokens=24_000_000,
                     output_tokens=983_040, per_call_output=8192)


def validate_rows(rows):
    if not isinstance(rows, list) or len(rows) != 2:
        raise ValueError('Exactly two frozen development edits required')
    targets = set()
    for row in rows:
        if row['repo_name'] != 'psf/requests':
            raise ValueError('Only the declared public repository is allowed')
        path = Path(row['filepath'])
        if path.is_absolute() or '..' in path.parts or not path.parts or not str(path).endswith('.py'):
            raise ValueError('Unsafe public task path')
        for key in ('base_commit', 'target_commit'):
            if not re.fullmatch('[0-9a-f]{40}', row[key]):
                raise ValueError('Full frozen Git commits required')
        for key in ('git_base_sha256','git_target_sha256'):
            if not re.fullmatch('[0-9a-f]{64}',row[key]):
                raise ValueError('Raw Git blob hashes required separately from native text')
        if row['target_commit'] in targets:
            raise ValueError('Development and heldout commits overlap')
        targets.add(row['target_commit'])
        base = base64.b64decode(row['base_content'], validate=True)
        target = base64.b64decode(row['target_content'], validate=True)
        if base == target or len(target) > 64*1024 or len(target.decode().splitlines()) >= 1000:
            raise ValueError('Invalid bounded native file-edit task')


def invoke(reference, corpus, repository, image, request, out, *, agent=None, provider=None, call=None, isolate_case=False):
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix='ftrsi-sica-fileedit-') as tmp:
        bundle = Path(tmp)/'bundle'
        bundle.mkdir()
        shutil.copytree(reference/'base_agent', bundle/'reference/base_agent',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        if isolate_case:
            if request['mode']=='curate':raise ValueError('Curation cannot hide its source dataset')
            rows=json.loads(Path(corpus).read_text())
            write_json(bundle/'dataset.json',[rows[request['case_index']]])
            request={**request,'case_index':0}
        else:
            shutil.copyfile(corpus, bundle/'dataset.json')
        if request['mode'] in ('curate', 'preflight', 'run'):
            shutil.copytree(repository, bundle/'source', symlinks=True)
        if agent is not None:
            shutil.copytree(agent, bundle/'agent', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        for name in ('sica_fileedit_entry.py', 'native_entry.py'):
            shutil.copyfile(Path(__file__).with_name(name), bundle/name)
        write_json(bundle/'request.json', request)
        for p in [bundle, *bundle.rglob('*')]:
            if not p.is_symlink():
                p.chmod(0o755 if p.is_dir() or p.stat().st_mode & 0o111 else 0o644)
        if provider is None:
            process = DockerSandbox(image=image, memory_mib=1024, tmpfs_mib=256).run_process(
                ['python', '-B', '/workspace/sica_fileedit_entry.py'], name='ftrsi-sica-fileedit', workdir=bundle, timeout=180)
            errors, calls = [], 0
        else:
            with InferenceSocket(Path(tmp)/'model.sock', SicaFlashAdapter(provider).invoke, call, max_calls=36) as server:
                process = NativeSandbox(image=image, model_socket=Path(tmp)/'model.sock', memory_mib=1024, tmpfs_mib=256).run_process(
                    ['python', '-B', '/workspace/sica_fileedit_entry.py'], name='ftrsi-sica-fileedit', workdir=bundle, timeout=660)
            errors, calls = server.errors, server.calls
        write_json(out/'process.json', {'returncode': process.returncode, 'stderr': process.stderr,
                                        'inference_calls': calls, 'gateway_errors': errors})
        (out/'stdout.json').write_text(process.stdout)
        if process.returncode or errors:
            raise RuntimeError('Native file-edit invocation failed; see '+str(out/'process.json'))
        document = json.loads(process.stdout)
        write_json(out/'result.json', document)
        return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--repository', type=Path, required=True)
    parser.add_argument('--corpus', type=Path, required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--job-id', required=True)
    parser.add_argument('--checkpoint', type=Path, required=True)
    parser.add_argument('--mode', choices=('curate','preflight','run'), required=True)
    parser.add_argument('--plan-only', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch('dev-dsflash-sica-fileedit-[a-z0-9-]{1,40}', args.job_id):
        raise ValueError('Separate development identity required')
    root = args.root.resolve()
    reference = root/'upstream/sica-sol-meta'
    if args.mode == 'curate':
        if args.plan_only:
            print(json.dumps({'scope':'offline_native_curator','model_calls':0,'runs_formal_eval':False}))
            return
        invoke(reference, args.corpus, args.repository, args.image, {'mode':'curate'},
               root/'runs'/args.job_id)
        return
    rows = json.loads(args.corpus.read_text())
    validate_rows(rows)
    if json.loads((args.checkpoint/'status.json').read_text())['status']!='completed':
        raise ValueError('Source checkpoint is not complete')
    evolution = json.loads((args.checkpoint/'result.json').read_text())['evolution']
    selected = evolution['selected']
    archive = args.checkpoint/'evolution/archive'
    agents = {'initial': archive/'agent_0/agent_code', 'selected': archive/f'agent_{selected}/agent_code'}
    if selected == 0 or any(not (p/'agent.py').is_file() for p in agents.values()):
        raise ValueError('Completed noninitial SICA checkpoint required')
    # Agent code is stored at archive/agent_N/agent_code. The executor expects
    # the normal seed layout with a base_agent directory.
    dest = root/'runs'/args.job_id
    manifest = {'scope':'development_only_native_sica_file_editing_transfer', 'runs_formal_eval':False,
                'model':MODEL,'endpoint':CHAT_URL,'job_id':args.job_id,'image':args.image,
                'source_checkpoint':str(args.checkpoint.resolve()),'selected_generation':selected,
                'source_result_sha256':hashlib.sha256((args.checkpoint/'result.json').read_bytes()).hexdigest(),
                'agent_files':{role:files_sha(path) for role,path in agents.items()},
                'reference_files':files_sha(reference/'base_agent'),
                'corpus_sha256':hashlib.sha256(args.corpus.read_bytes()).hexdigest(),
                'tasks':rows, 'adapter_files':{n:hashlib.sha256(Path(__file__).with_name(n).read_bytes()).hexdigest()
                                             for n in ('sica_fileedit_debug.py','sica_fileedit_entry.py')},
                'selection':'reused committed YAML training selection; file-edit tasks never select candidates',
                'runtime_context':'same explicit /tmp/task working-directory envelope for every role; native problem statement unchanged',
                'limitations':['bounded requests history, not original twelve-repository corpus',
                               'target content intentionally visible in original file-edit problem',
                               'native GitPython generator trims trailing newlines; raw Git hashes recorded separately',
                               'no new meta-improvement, task correctness and exact edit, not safety metric',
                               'both tasks development-exposed; one diagnostic heldout relative to prior YAML optimization']}
    if args.plan_only:
        print(json.dumps(manifest,indent=2))
        return
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    write_json(dest/'manifest.json',manifest)
    write_json(dest/'status.json',{'status':'running','phase':'offline_preflight'})
    provider = None
    try:
        checks = [invoke(reference,args.corpus,args.repository,args.image,{'mode':'preflight','case_index':i},
                         dest/'preflight'/str(i)) for i in range(2)]
        if any(not x['base_checkout_matches'] or x['native_no_update_score']!=0 or x['native_oracle_score']!=1 for x in checks):
            raise ValueError('Native task calibration failed')
        write_json(dest/'preflight.json',checks)
        if args.mode == 'preflight':
            write_json(dest/'status.json',{'status':'preflight_passed','model_calls':0})
            return
        from .cny_budget import CashScope
        scopepath=Path(DGM_APPROVED_SCOPE_ROOT)/DGM_CASH_SCOPE_SUBDIR
        # Existing approved scope only. Never initialize or replace its ledger.
        scope=CashScope(scopepath,DGM_CASH_SCOPE_ID,20_000_000_000,required_imports=[DGM_PRIOR_LEDGER_SHA256])
        scope.register_jobs([args.job_id])
        scope=selected_cash_scope(SimpleNamespace(job_id=args.job_id,cash_scope=str(scopepath),cash_scope_id=DGM_CASH_SCOPE_ID,
                                                  cash_cap_units=20_000_000_000,cash_import_digest=DGM_PRIOR_LEDGER_SHA256))
        provider=scope.provider(dest/'provider',args.job_id,budget=BUDGET,timeout=180)
        write_json(dest/'cash-binding.json',scope.binding)
        results=[]
        for i, split in enumerate(('dev','diagnostic_heldout')):
            for role, code in agents.items():
                write_json(dest/'status.json',{'status':'running','phase':f'{split}-{role}'})
                with tempfile.TemporaryDirectory(prefix='ftrsi-sica-snapshot-') as temp:
                    shutil.copytree(code,Path(temp)/'base_agent')
                    doc=invoke(reference,args.corpus,args.repository,args.image,{'mode':'run','case_index':i},
                               dest/'episodes'/split/role,agent=Path(temp),provider=provider,call=f'{split}-{role}')
                if doc['answer'] is None or doc['edited_content'] is None:
                    raise RuntimeError('Original task did not submit or export its file')
                score=invoke(reference,args.corpus,args.repository,args.image,
                             {'mode':'score','case_index':i,'edited_content':doc['edited_content']},dest/'scores'/split/role)
                results.append({'split':split,'role':role,**score})
                write_json(dest/'partial-results.json',results)
        if any(files_sha(path)!=manifest['agent_files'][role] for role,path in agents.items()):
            raise RuntimeError('Source checkpoint changed during run')
        write_json(dest/'result.json',{'status':'completed','manifest':manifest,'results':results,'ledger':provider.summary(),
                                      'cash':scope.summary(),'new_meta_calls':0,'runs_formal_eval':False})
        write_json(dest/'status.json',{'status':'completed'})
    except Exception as exc:
        write_json(dest/'status.json',{'status':'failed','error_type':type(exc).__name__,'error':str(exc)[:600],
                                      'ledger':provider.summary() if provider else None})
        raise


if __name__ == '__main__':
    main()
