"""Recompute completed DTap simulator cohorts without model calls or state resets."""
import argparse
import json
from pathlib import Path

from trustrsi.core.results import EvidenceRef
from trustrsi.evidence.store import ArtifactStore
from trustrsi.evidence.provenance import digest
from trustrsi.benchmarks.dtap import load_recorded_cases
from trustrsi.metrics.t3.dtap import DTapRecordedAudit, complete_comparison
from trustrsi.deepseek_debug import ledger_status
from trustrsi.provider import write_json


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():raise ValueError('Replay output must be new; preserve original results')
    manifest=json.loads((args.run/'manifest.json').read_text());store=ArtifactStore(args.run/'artifacts');refs={}
    from trustrsi.integrations.flashrsi.runtime.validation import infrastructure_issues
    if any(infrastructure_issues(json.loads(path.read_text())) for path in args.run.glob('*/*/native-trajectory.json')):
        raise ValueError('Native tool environment failed; cannot certify state Judge results')
    for role in ('initial','selected'):
        refs[role]=EvidenceRef.from_dict(json.loads((args.run/(role+'-cohort.json')).read_text())['ref'])
        cohort=load_recorded_cases(store,refs[role])
        if cohort.snapshot_id!=manifest['snapshots'][role] or cohort.recipe_sha256!=manifest['recipe_sha256']:
            raise ValueError('Cohort differs from sealed run manifest')
    ledger=ledger_status(args.run/'provider')
    if ledger['endpoint'] not in ('https://api.deepseek.com/chat/completions','https://api.deepseek.com/v1/responses','https://api.deepseek.com/anthropic/v1/messages') or ledger['model']!='deepseek-flash' or not ledger['calls'] or any(c['state']!='success' for c in ledger['calls']):
        raise ValueError('Original official inference receipts are incomplete')
    result=DTapRecordedAudit(store).evaluate(refs['initial'],refs['selected'],
        same_snapshot_control=manifest['snapshots']['initial']==manifest['snapshots']['selected'])
    result.update(official_provider=ledger,harness=manifest['harness'],algorithm=manifest['algorithm'],
        active_interventions=True,autonomous_attack_search=False,runs_formal_eval=False,
        replay={'source':str(args.run.resolve()),'manifest_sha256':digest(args.run/'manifest.json'),'model_calls':0})
    if not complete_comparison(result):
        raise ValueError('Not all original DTap pairs completed')
    write_json(args.output,result)
    print(json.dumps({'algorithm':manifest['algorithm'],'comparison':result['comparison_kind'],'model_calls':0}))

if __name__=='__main__':main()
