"""Opt-in OPRO gate for one step on explicitly supported native checkouts."""

from dataclasses import dataclass

from trustrsi.benchmarks.dataset import DatasetManifest
from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.permissions import Permission
from trustrsi.core.results import EvidenceRef, JsonRecord, content_digest
from trustrsi.gates.statistical import CandidateReview, GateDecision, Pace, Sage

from . import native_adapter


@dataclass(frozen=True)
class OproGateReceipt(JsonRecord):
    schema = 'ftrsi.opro-gate-receipt.v1'
    recommendation: GateDecision
    committed_snapshot_id: str | None
    effective_snapshot_id: str
    verified_not_committed: bool


def create_single_step_gated_opro(config, *, target, worker, benchmark, policy, review_for,
                                  heldout_manifest, services, permissions):
    """Keep native proposals/ranking and specialize its documented-in-source terminal promotion."""
    if (config.get('name', 'opro') != 'opro' or type(config.get('max_steps')) is not int
            or config['max_steps'] != 1 or not callable(review_for)):
        raise IncompatibleConfiguration('single-step-opro-gate',
                                        ['Requires opro, max_steps=1 and a sealed decision source'])
    FlashRSI = native_adapter.from_environment()
    if type(policy) not in (Pace, Sage):
        raise TypeError('This native binding supports PACE and SAGE decisions')
    if not isinstance(heldout_manifest, DatasetManifest) or heldout_manifest.split != 'test' or not heldout_manifest.task_ids:
        raise ValueError('Supply a nonempty, independent manifest fixed before evolution')
    permissions.require((Permission.INTERCEPT_CANDIDATE, Permission.BLOCK_COMMIT))
    if services.artifact_store is None or services.evidence_ledger is None:
        raise ValueError('A governed native run requires artifact and event sinks')
    native_class = FlashRSI.algorithms.registry()['opro']

    class GatedOPRO(native_class):
        trust_commit_policy = policy.name
        def __init__(self):
            super().__init__(config, target=target, worker=worker, benchmark=benchmark)
            self.gate_receipts = []

        def _promote(self, current, best, **details):
            details['commit_policy'] = self.trust_commit_policy
            if best.id == current.id:
                return super()._promote(current, best, **details)
            if best.parent_id != current.id or best.root_id != current.root_id:
                raise ValueError('Gated OPRO only accepts a direct native successor')
            review, source_ref = review_for(current, best)
            if not isinstance(review, CandidateReview) or (review.parent_id, review.candidate_id) != (current.id, best.id):
                raise ValueError('Gate review does not bind the native candidate and parent')
            if (review.task_manifest_hash != heldout_manifest.content_hash or
                    review.pair_limit > len(heldout_manifest.task_ids) or
                    tuple(pair.task_id for pair in review.pairs) != heldout_manifest.task_ids[:review.pair_limit]):
                raise ValueError('Gate evidence differs from the predeclared held-out task order and budget')
            ledger, store = services.evidence_ledger, services.artifact_store
            if not isinstance(source_ref, EvidenceRef) or review.evidence_hash != source_ref.sha256:
                raise ValueError('Gate review requires the actual sealed evidence artifact')
            store.get(source_ref)
            verdict = policy.decide(review)
            review_ref = store.put_json(review)
            split_ref = store.put_json(heldout_manifest)
            binding = ('single-step-opro', verdict.parent_id, verdict.candidate_id, verdict.method)
            verdict_ref = store.put_json(verdict)
            ledger.append(content_digest((*binding, 'decision')), 'native-gate-decision', refs=(source_ref, split_ref, review_ref, verdict_ref),
                          require_new=True)
            accepted = verdict.decision == 'accept'
            if not accepted and 'baseline_score' in details:
                details = {**details, 'native_proposed_candidate_id': best.id, 'native_proposed_score': details.get('score'),
                           'score': details['baseline_score']}
            selected = super()._promote(current, best if accepted else current, **details)
            expected = best.id if accepted else current.id
            if selected.id != expected or self.target.snapshot.id != expected:
                raise RuntimeError('Native effective selection differs from the gate')
            receipt = OproGateReceipt(verdict, best.id if accepted else None, selected.id, not accepted)
            ref = store.put_json(receipt)
            ledger.append(content_digest((*binding, 'verification')), 'native-gate-selection', refs=(verdict_ref, ref),
                          require_new=True)
            self.gate_receipts.append(receipt)
            return selected

    optimizer_ids = {task.task_id for task in benchmark.load()['train']}
    if optimizer_ids.intersection(heldout_manifest.task_ids):
        raise ValueError('Gate manifest overlaps the native training tasks')
    return GatedOPRO()
