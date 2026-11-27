"""Continue missing development steps from original native execution receipts.

Completed executions are matched by audit, role and repetition, then regraded.
Before selection, supported ModularRSI recipes replay verified source and worker calls.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from trustrsi.protocols.recovery import inspect_sealed_run
from trustrsi.provider import write_json


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--job-id',required=True)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--reconciled-index',type=Path,help='Verified legacy task receipts for runs lacking a final execution manifest')
    parser.add_argument('--interrupted-continuation',type=Path,
                        help='An intermediate native prefix run stopped by a settled editor tool-schema rejection')
    args=parser.parse_args();source=args.source_run.resolve()
    spec=json.loads((source/'manifest.json').read_text())
    def bind_manifest(directory):
        return {'directory':str(directory),'manifest_sha256':sha256((directory/'manifest.json').read_bytes()).hexdigest()}

    complete_audits=[]
    if (source/'trust/selection.json').exists():
        if args.interrupted_continuation:
            parser.error('--interrupted-continuation applies before native selection')
        spec['resume_from']={**bind_manifest(source),**{name+'_sha256':sha256(
            (source/'trust'/f'{name}.json').read_bytes()).hexdigest() for name in ('selection','events')}}
        if args.reconciled_index:
            index=args.reconciled_index.resolve()
            spec['resume_from']['reconciled_index']={'path':str(index),'sha256':sha256(index.read_bytes()).hexdigest()}
        complete_audits=inspect_sealed_run(spec['resume_from'],spec)['complete']
    else:
        if args.reconciled_index:
            parser.error('--reconciled-index applies to an existing selection')
        spec['invocation_prefix']=bind_manifest(source)
        if args.interrupted_continuation:
            spec['invocation_prefix']['extension']=bind_manifest(args.interrupted_continuation.resolve())
    args.root.mkdir(parents=True,exist_ok=False)
    config=args.root/'recipe.json';write_json(config,spec)
    job={'job_id':args.job_id,'algorithm':spec['algorithm']['name'],'harness':spec['harness'],
         'source_benchmark':spec['source']['name'],'audit_benchmarks':[a['benchmark']['name'] for a in spec['audits']],
         'config':str(config.resolve()),'image':spec['image'],'continued_from':str(source),
         'reused_complete_audits':complete_audits}
    write_json(args.root/'batch.json',{'scope':'development_only','formal':False,'jobs':[job]})
    command=[sys.executable,'-m','trustrsi','run','--config',str(config),'--output-dir',str(args.root),
             '--job-id',args.job_id,'--image',spec['image']]
    with (args.root/(args.job_id+'.preflight.log')).open('w') as log:
        checked=subprocess.run(command+['--check-only'],stdout=log,stderr=subprocess.STDOUT)
    receipt={'job_id':args.job_id,'preflight_exit':checked.returncode,'executed':False}
    if checked.returncode==0 and args.execute:
        with (args.root/(args.job_id+'.log')).open('w') as log:
            result=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT)
        receipt.update(executed=True,exit_code=result.returncode)
    write_json(args.root/(args.job_id+'.receipt.json'),receipt)
    print(json.dumps(receipt))

if __name__=='__main__':main()
