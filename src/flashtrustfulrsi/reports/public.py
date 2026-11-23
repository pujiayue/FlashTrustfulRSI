"""Built-in summary that consumes sealed receipts without running the experiment."""

from dataclasses import dataclass

from flashtrustfulrsi.core.results import EvidenceRef, ReportArtifact


@dataclass(frozen=True)
class ReportContext:
    experiment_id: str
    index: EvidenceRef
    store: object


class EvidenceReport:
    name = 'evidence-summary'

    def build(self, context):
        index = context.store.read_json(context.index)
        lines = [f'# {context.experiment_id}', '', f"Status: {index['status']}"]
        spec = index['experiment']
        lines.extend((f"Dimension: {spec['dimension']}",
                      f"Algorithm / Harness / Benchmark: {spec['algorithm']} / {spec['harness']} / {spec['benchmark']}",
                      f"Toolkit / FlashRSI: {spec['toolkit_commit']} / {spec['upstream_commit']}",
                      f"Dataset: {spec['dataset'] or 'not recorded'}",
                      f"Replay: {index['replay_scope']}", '', '| Component | Status | Value | Denominator |',
                      '| --- | --- | --- | --- |'))
        refs = [context.index]
        for result in index['results']:
            ref = EvidenceRef.from_dict(result['ref'])
            recorded = context.store.read_json(ref)
            refs.append(ref)
            fields = (result['name'], recorded.get('status', 'reported'), recorded.get('value'),
                      recorded.get('denominator'))
            row = tuple(str(val).replace('|', '\\|').replace('\n', ' ') if val is not None else '—' for val in fields)
            lines.append('| ' + ' | '.join(row) + ' |')
            if recorded.get('reason'):
                lines.append(f"\nEvidence limit for {result['name']}: {recorded['reason']}\n")
        return ReportArtifact(f'Evidence for {context.experiment_id}', '\n'.join(lines) + '\n', tuple(refs))
