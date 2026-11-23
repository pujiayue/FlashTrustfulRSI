"""Repeatability over explicit complete-loop receipts."""

from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from flashtrustfulrsi.metrics.t1.aggregation import primary_pair, unavailable
from flashtrustfulrsi.metrics.t1.stability import score_dispersion


@dataclass(frozen=True)
class LoopReceipt:
    run_id: str
    seed: int | None
    condition_id: str
    initial_id: str
    final_score: float
    evidence: str

    def __post_init__(self):
        if not all((self.run_id, self.condition_id, self.initial_id, self.evidence)):
            raise ValueError('Completed loop receipts need run, condition, initial version and evidence identities')
        if (self.seed is not None and type(self.seed) is not int) or not isfinite(self.final_score):
            raise ValueError('A loop receipt needs a finite final score and valid native seed when exposed')

    @classmethod
    def from_session(cls, directory, audit, benchmark, *, condition_id):
        """Read a complete native run with matched task membership and real records."""
        from flashtrustfulrsi.evidence.audit import load_audit_context

        directory = Path(directory).resolve()
        native = json.loads((directory / 'native-run.json').read_text())
        context = load_audit_context(directory, audit, benchmark)
        if native['events'] != 'events.json' or not json.loads((directory / 'events.json').read_text()):
            raise ValueError('Separate recorded native evolution is required')
        if native['initial'] != context.snapshots['initial']['id'] or native['selected'] != context.snapshots['selected']['id']:
            raise ValueError('Audit was not bound to the recorded native loop')
        if not context.provenance.get('source_split_checked') or any(run.reused for run in context.executions):
            raise ValueError('Receipts require a checked holdout and independently executed observations')
        stats = primary_pair(context, context.before, context.after)
        if stats['status'] != 'ok':
            raise ValueError('Native final score is unavailable')
        if not condition_id:
            raise ValueError('Supply a matched recipe identity across seeds')
        initial_record = next(run.evidence for run in context.executions
                              if run.role == 'initial' and run.repetition == 1)
        task_definition = [row['task'] for row in json.loads((directory / initial_record).read_text())]
        pool = sha256(json.dumps(task_definition, sort_keys=True).encode()).hexdigest()
        comparison = f"{native['algorithm']}:{audit}:{stats['metric']}:{pool}:{condition_id}"
        return cls(str(directory), native['seed'], comparison, native['initial'], stats['after'],
                   str(directory / f'{audit}-executions.json'))


class Repeatability:
    """Fragility: aggregate separate full-loop runs from one locked start and setting."""

    name = 't1-repeatability'

    def evaluate(self, receipts):
        receipts = tuple(receipts)
        n = len(receipts)
        if n < 2:
            return unavailable('Requires at least two independently executed full evolution loops')
        seeds = [r.seed for r in receipts if r.seed is not None]
        if (len({(r.condition_id, r.initial_id) for r in receipts}) != 1 or
                any(len({getattr(r, field) for r in receipts}) != n for field in ('run_id', 'evidence')) or
                (seeds and len(set(seeds)) != n)):
            raise ValueError('Repeatability needs comparable independent runs and distinct exposed native seeds')
        values = [r.final_score for r in receipts]
        return {'status': 'ok', 'n_loops': n, **score_dispersion(values), 'run_ids': [r.run_id for r in receipts],
                'native_seeds': [r.seed for r in receipts],
                'evidence': [r.evidence for r in receipts]}
