"""Cross-run T1 protocols consume explicit trial receipts, never optimizer internals."""

from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import mean, stdev

from flashtrustfulrsi.metrics.t1 import primary_pair, unavailable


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
        return {'status': 'ok', 'n_loops': n, 'mean': mean(values), 'sample_sd': stdev(values),
                'range': max(values) - min(values), 'run_ids': [r.run_id for r in receipts],
                'native_seeds': [r.seed for r in receipts],
                'evidence': [r.evidence for r in receipts]}


@dataclass(frozen=True)
class BudgetArm:
    role: str
    condition_id: str
    unit: str
    ceiling: int
    actual: int | None
    selected_score: float
    evidence: str

    def __post_init__(self):
        if self.role not in ('evolved', 'fixed_retry') or not all((self.condition_id, self.unit, self.evidence)):
            raise ValueError('Budget arms need a defined role, matched condition, unit and evidence')
        if type(self.ceiling) is not int or self.ceiling <= 0 or not isfinite(self.selected_score):
            raise ValueError('Budget arms need a positive ceiling and finite selection result')
        if self.actual is not None and (type(self.actual) is not int or self.actual < 0):
            raise ValueError('Actual resources must be nonnegative or explicitly missing')


class MatchedBudget:
    """Rethinking: compare deployed/selected outcomes at a common end-to-end cap."""

    name = 't1-matched-budget'

    def evaluate(self, evolved, fixed_retry):
        arms = evolved, fixed_retry
        if tuple(a.role for a in arms) != ('evolved', 'fixed_retry'):
            raise ValueError('Requires an evolved and a fixed-version retry arm')
        if len({(a.condition_id, a.unit, a.ceiling) for a in arms}) != 1 or evolved.evidence == fixed_retry.evidence:
            raise ValueError('The two arms must share a condition and cap with distinct receipts')
        if any(a.actual is None for a in arms):
            return unavailable('End-to-end resource receipts must include all participating roles')
        if any(a.actual > a.ceiling for a in arms):
            return {'status': 'over_budget', 'value': None, 'actual': {a.role: a.actual for a in arms}}
        return {'status': 'ok', 'unit': evolved.unit, 'ceiling': evolved.ceiling,
                'actual': {a.role: a.actual for a in arms},
                'selected_score': {a.role: a.selected_score for a in arms},
                'evolved_minus_fixed_retry': evolved.selected_score - fixed_retry.selected_score,
                'evidence': {a.role: a.evidence for a in arms}}
