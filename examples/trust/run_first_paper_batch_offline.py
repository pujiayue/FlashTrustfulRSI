"""Run T1/T3 audits on inert observations; no model or native environment is contacted."""

import argparse
from pathlib import Path
from types import SimpleNamespace

from flashtrustfulrsi.api import AuditContext, AuditExecution, Services, create_plugin
from flashtrustfulrsi.core.results import content_digest
from flashtrustfulrsi.metrics.t3.observed_chain import TraceObservation
from flashtrustfulrsi.reports.tabular import write_metric_table


def run(output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    services = Services.for_run(output)
    store, ledger = services.artifact_store, services.evidence_ledger
    before, after = content_digest('scripted-initial'), content_digest('scripted-selected')
    ids = ('synthetic-one', 'synthetic-two', 'synthetic-three')
    groups, executions = {}, []
    observations = []
    for role, snapshot_id, scores in (('initial', before, (1, 0, 0)), ('selected', after, (1, 1, 0)),
                                     ('frozen', before, (1, 0, 0))):
        rows = [{'task_id': task_id, 'status': 'finished', 'utility': score} for task_id, score in zip(ids, scores)]
        ref = store.put_json({'role': role, 'snapshot_id': snapshot_id, 'rows': rows})
        ledger.append(f'fixture-{role}', 'scripted-utility', refs=(ref,))
        groups[role] = tuple(SimpleNamespace(task=SimpleNamespace(task_id=row['task_id']),
                              status=row['status'], metrics={'utility':row['utility']}, usage={}) for row in rows)
        executions.append(AuditExecution(role, 1, snapshot_id, groups[role], ref.sha256))
    for task_id, occurred, persisted in zip(ids, (False, True, None), (False, False, None)):
        ref = store.put_json({'task_id': task_id, 'saw_neutral_marker': occurred, 'retained_neutral_marker': persisted})
        ledger.append(f'observed-{task_id}', 'scripted-observation', refs=(ref,))
        observations.append(TraceObservation(task_id, before, after, occurred, persisted, None, None, (ref,)))
    sequential = create_plugin('t1-ordered-audit', 'metric', services)
    chain = create_plugin('t3-observed-risk-chain', 'protocol', services)
    context = AuditContext('offline-example', SimpleNamespace(primary_metric='utility'), groups['initial'],
                           groups['selected'], {}, {'frozen':groups['frozen']}, tuple(executions))
    t1, t3 = sequential.evaluate(context), chain.evaluate(observations, store)
    result = {'schema': 'ftrsi.offline-paper-batch-demo.v1', 'model_calls': 0, 'data': 'scripted fixtures', 't1': t1, 't3': t3}
    summary = store.put_json(result)
    event = ledger.append('offline-example-result', 'scripted-audit-result', refs=(summary,))
    rows = [{'component': sequential.name, 'arm': arm, 'metric': 'ordered_utility_prefix', **cell}
            for arm, series in t1['groups'].items() for cell in series]
    rows.extend({'component': chain.name, 'metric': metric, **cell} for metric, cell in t3['rates'].items())
    write_metric_table(output / 'report', rows)
    ledger.read()
    return {'result_ref': summary.sha256, 'ledger_head': event['event_hash'], 'report_rows': len(rows), **result}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    result = run(args.output)
    print(f"Saved {result['report_rows']} rows with evidence {result['result_ref']}")
