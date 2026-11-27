"""Run explicitly frozen development recipes, never infer whole-grid success.

A batch uses one source recipe. Auditing another benchmark is transfer evidence,
not evidence that the method was trained on that benchmark. Existing run IDs are
never retried automatically, including failed/pending calls.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from trustrsi.integrations.flashrsi import native_inventory
from trustrsi.integrations.flashrsi.runtime import CONTEXT_HARNESSES, TOOL_REMINDER_HARNESSES
from trustrsi.legacy.searchqa_deepseek_dev import DEV_OVERRIDES
from trustrsi.integrations.flashrsi.runtime.recipes import modular_files
from trustrsi.legacy.searchqa_formal import TEXT_METHODS
from trustrsi.provider import write_json
from trustrsi.evidence.provider_receipts import official_provider_counts


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base',type=Path,required=True)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--image',required=True)
    p.add_argument('--mini-image',required=True)
    p.add_argument('--claude-image',required=True)
    p.add_argument('--algorithms',nargs='+')
    p.add_argument('--seed', type=int, help='Explicit native evolution seed for independent complete-loop repeats')
    p.add_argument('--requests',type=int,default=120)
    p.add_argument('--target-turns',type=int,default=8)
    p.add_argument('--process-cpu-seconds', type=int, help='CPU seconds per process in the native snapshot container')
    p.add_argument('--target-timeout',type=int,default=600)
    p.add_argument('--codex-reasoning-effort',choices=('none','low','high','max'))
    p.add_argument('--codex-container-sandbox',action='store_true',help='Use native Codex shell inside the existing isolated Docker boundary')
    p.add_argument('--tool-contract-reminder',action='store_true',help='Record an explicit live tool-schema reminder on supported native harness targets')
    p.add_argument('--claude-scratch-shell',action='store_true',help='Enable native Claude Code Bash in its isolated development container')
    formats=p.add_mutually_exclusive_group()
    formats.add_argument('--modular-json-suffix',action='store_true',help='Explicitly preserve a sole trailing ModularRSI JSON response, with raw output receipt')
    formats.add_argument('--modular-json-envelope',action='store_true',help='Use one authoritative leading ModularRSI JSON value with optional plain rationale')
    p.add_argument('--pairs',nargs='+',help='Explicit method:harness cells, for diagnosed retries')
    p.add_argument('--harnesses',nargs='+',default=sorted(CONTEXT_HARNESSES))
    p.add_argument('--execute',action='store_true')
    p.add_argument('--skip-existing-from',type=Path,action='append',default=[])
    p.add_argument('--parallel',type=int,choices=(1,2),default=1)
    p.add_argument("--per-call-output",type=int,default=8192)
    args=p.parse_args()
    from trustrsi.experiments.configs.compose import read_spec
    base=read_spec(args.base)
    inventory=native_inventory()
    algorithms=args.algorithms or sorted(inventory['algorithms'])
    if set(algorithms)-set(inventory['algorithms']) or set(args.harnesses)-CONTEXT_HARNESSES:
        p.error('Unknown method or harness with no runtime binding')
    if args.pairs and set(args.pairs)-{f'{m}:{h}' for m in algorithms for h in args.harnesses}:
        p.error('Pairs must belong to the selected method/harness inventory')
    args.root.mkdir(parents=True,exist_ok=True)
    recipes=args.root/'recipes';recipes.mkdir(exist_ok=True)
    package=Path(__file__).resolve().parents[1]/'src/trustrsi'
    def code_identity():
        files={str(path.relative_to(package)):hashlib.sha256(path.read_bytes()).hexdigest()
               for path in sorted(package.rglob('*.py'))}
        files['batch_launcher']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        return files
    frozen_code=code_identity()
    code_hash=hashlib.sha256(json.dumps(frozen_code,sort_keys=True).encode()).hexdigest()
    identity_path=args.root/'code-files.json'
    if identity_path.exists() and json.loads(identity_path.read_text())!=frozen_code:
        raise ValueError('Existing batch has a different code identity; use a new directory')
    write_json(identity_path,frozen_code)
    jobs=[]
    for method in algorithms:
        for harness in args.harnesses:
            if args.pairs and f'{method}:{harness}' not in args.pairs:continue
            spec=copy.deepcopy(base);spec['harness']=harness
            spec['target']={'timeout':args.target_timeout}
            if args.process_cpu_seconds is not None:
                spec['target']['process_cpu_seconds']=args.process_cpu_seconds
            if args.claude_scratch_shell and harness=='claude_code':
                spec['target']['scratch_shell']=True
            if args.tool_contract_reminder and harness in TOOL_REMINDER_HARNESSES:
                spec['target']['tool_contract_reminder']=True
            if harness!='codex':spec['target']['max_turns']=args.target_turns
            elif args.codex_reasoning_effort is not None:spec['target']['reasoning_effort']=args.codex_reasoning_effort
            if harness=='codex' and args.codex_container_sandbox:spec['target']['container_sandbox']=True
            spec['algorithm']={'name':method,'max_steps':1,**DEV_OVERRIDES.get(method,{})}
            if method in ('rrsi','modular_rsi'):spec['algorithm'].pop('max_steps',None)
            if method=='modular_rsi':
                spec['algorithm'].update(modules=modular_files(harness),batch_size=1,validation_samples=1,edit_budget=1)
            if method=='arbor':spec['algorithm']={'name':method,'max_cycles':1,'max_attempts':1}
            if args.seed is not None:
                spec['algorithm']['seed']=args.seed
            spec['worker']=({'type':'llm'} if method in TEXT_METHODS else
                {'type':'miniagent','image':args.mini_image,'max_turns':22,'timeout':1200,'instruction':('Use only the supplied context and declared offline tools. Never invent tool names. '
                 'Do not add web_search or read_url. Prefer one focused change. '
                 'Evidence quotes must be exact substrings of decoded trace values, without field names or JSON escaping. '
                 'Obey the optimizer requested final schema exactly, including required tags such as <ARBOR>. '
                 'For analysis/review questions with a JSON schema, return ONLY the requested JSON, without prose or fences. '
                 'Analysis/review may have no checkout; judge the supplied evidence without searching for absent files. '
                 'Put explanations inside the schema fields, never outside the JSON. Editing requests instead require actual file edits.')})
            if method=='skillopt':
                spec['worker']['skill_path_guidance'] = True
                spec['worker']['instruction'] = (
                    'Propose edits that preserve the format of the selected skill file. '
                    'Put free-form advice in an editable Markdown skill. For a JSON asset, '
                    'edit text inside its existing string fields and keep one valid JSON document.')
            if method=='rrsi':
                spec['worker']['instruction'] += (
                    ' For RRSI digests, cite a few decisive excerpts from actual string values, '
                    'such as the original answer or message content. Keep quote a JSON string. '
                    'Describe boolean flags and numeric counters in notes without quoting them.')
            if method=='arbor':
                spec['worker']['instruction']+=(' For Arbor coordination this is a one-cycle development run: '
                    'keep the hypothesis tree small. Expand one useful direction, then one experiment beneath it; '
                    'when a pending leaf at depth >= 2 exists, prefer running it over adding duplicate root directions. '
                    'Use the actual node IDs and obey all original action constraints. Stop only for a stated valid reason. '
                    'Do not spend the 12 planning actions repeatedly expanding and pruning equivalent hypotheses.')
            if method=='modular_rsi':
                if args.modular_json_suffix:spec['worker']['output_format']='modular_json_suffix'
                if args.modular_json_envelope:spec['worker']['output_format']='modular_json_envelope'
                spec['worker']['instruction']+=(' For analysis, cite task IDs only from the current supplied task cohort; '
                    'previous findings are context, not additional current tasks. Targets must occur in the current editable-file list. '
                    'For analysis/review JSON, start the final answer with [ or {, respectively. '
                    + ('Follow the explicit envelope contract in the job prompt.' if args.modular_json_envelope else
                       'End with ] or }, respectively. Put every explanation inside the JSON fields. '
                       'Do not prefix the JSON with a review summary.'))
            spec['budget']={'requests':args.requests,'input_tokens':max(3000000,args.requests*25000),'output_tokens':max(500000,args.requests*4096),'per_call_output':args.per_call_output}
            encoded=json.dumps(spec,sort_keys=True).encode();tag=hashlib.sha256(encoded).hexdigest()[:8]
            slug=f'{method.replace("_","-")}-{harness.replace("_","-")}'
            ident=f'dev-dsflash-compose-{slug[:23]}-{tag}'
            path=recipes/(ident+'.json')
            if path.exists() and json.loads(path.read_text())!=spec:raise ValueError('Recipe changed')
            write_json(path,spec)
            image=args.mini_image if harness=='miniagent' else args.claude_image if harness=='claude_code' else args.image
            jobs.append({'job_id':ident,'algorithm':method,'harness':harness,'source_benchmark':spec['source']['name'],
                         'audit_benchmarks':[x['benchmark']['name'] for x in spec['audits']],
                         'config':str(path.resolve()),'image':image,'recipe_sha256':hashlib.sha256(encoded).hexdigest()})
    batch_manifest={'scope':'development_only','formal':False,'jobs':jobs,'code_sha256':code_hash}
    if (args.root/'batch.json').exists() and json.loads((args.root/'batch.json').read_text())!=batch_manifest:
        raise ValueError('Existing batch has different recipes; use a new directory')
    write_json(args.root/'batch.json',batch_manifest)
    def run(job):
        if code_identity()!=frozen_code:
            raise RuntimeError('Batch source changed; do not mix code versions in one batch')
        ident=job['job_id'];directory=args.root/'runs'/ident
        if directory.exists() or any((root/'runs'/ident).exists() for root in args.skip_existing_from):
            return {'job_id':ident,'status':'existing_run_not_resubmitted'}
        if (args.root/'STOP').exists():
            return {'job_id':ident,'status':'not_started_stop_requested'}
        cmd=[sys.executable,'-m','trustrsi','run','--config',job['config'],'--output-dir',str(args.root),
             '--job-id',ident,'--image',job['image']]
        with (args.root/(ident+'.preflight.log')).open('w') as log:
            checked=subprocess.run(cmd+['--check-only'],stdout=log,stderr=subprocess.STDOUT)
        row={'job_id':ident,'preflight_exit':checked.returncode,'executed':False}
        if checked.returncode==0 and args.execute and not (args.root/'STOP').exists():
            with (args.root/(ident+'.log')).open('w') as log:
                result=subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT)
            row.update(executed=True,exit_code=result.returncode)
            if result.returncode and any(v['insufficient_balance'] for v in official_provider_counts(directory)):
                # Do not dispatch more cells against an account that returned a real 402.
                (args.root/'STOP').touch(exist_ok=True)
                row['provider_blocker']='official_deepseek_insufficient_balance'
        write_json(args.root/(ident+'.receipt.json'),row)
        return row
    # Invocation IDs are stable. A caller must inspect an interrupted provider
    # ledger and use the recovery command, rather than submit a duplicate batch.
    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        rows=list(pool.map(run,jobs))
    write_json(args.root/'batch-result.json',rows)


if __name__=='__main__':main()
