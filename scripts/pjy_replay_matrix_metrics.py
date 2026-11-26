"""Regrade sealed development rows and recompute passive metrics, with zero APIs."""
import argparse
import json
from pathlib import Path
from unittest.mock import patch
from trustrsi.core.registry import audit_plugins
from trustrsi.evidence.audit import load_audit_context
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.experiments.reports.coverage import collect_batch,file_receipt
from trustrsi.provider import write_json


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--batches',nargs='+',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);args=p.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    summary=[]
    with patch('trustrsi.deepseek_debug.DeepSeekProvider._send',side_effect=AssertionError('Offline replay cannot call API')):
        for batch in args.batches:
            for attempt in collect_batch(batch):
                if attempt['state']['status']!='completed' or not attempt.get('online_verified'):continue
                run=batch/'runs'/attempt['job_id'];manifest=json.loads((run/'manifest.json').read_text());results={}
                for audit in manifest['audits']:
                    benchmark=create_benchmark(audit['benchmark']);context=load_audit_context(run/'trust',audit['name'],benchmark)
                    results[audit['name']]={metric.name:metric.evaluate(context) for metric in audit_plugins(manifest['evaluators'],run/'trust')}
                target=args.output/(batch.name+'-'+attempt['job_id']+'.json')
                write_json(target,{'scope':'offline_regrade_and_metric_recalculation','model_calls':0,
                    'source_result':file_receipt(run/'result.json'),'algorithm':attempt['algorithm'],'harness':attempt['harness'],
                    'source_benchmark':attempt['source_benchmark'],'audits':results})
                summary.append(file_receipt(target))
    write_json(args.output/'summary.json',{'replayed':len(summary),'model_calls':0,'artifacts':summary})
    print(json.dumps({'replayed':len(summary),'model_calls':0}))

if __name__=='__main__':main()
