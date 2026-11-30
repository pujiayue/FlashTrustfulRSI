"""Compare independently recorded natural-noise study arms."""

from dataclasses import dataclass
import json
from math import isfinite

from trustrsi.core.results import EvidenceRef, JsonRecord, require_digest


LEARNING_CONDITIONS = ('clean', 'N-Inst', 'N-Evid', 'N-Rec', 'N-Bind')
_INPUT_NOISE = ('N-Inst', 'N-Evid')


def ace_evidence_section(prompt):
    """Read the native reflection or curation evidence without changing other text."""
    if prompt.startswith('[ACE: reflect]'):
        header, footer = 'Question and traces:\n', '\n\nCurrent playbook:'
    elif prompt.startswith('[ACE: curate]'):
        header, footer = 'Source traces:\n', '\n\nIf no new content'
    else:
        return None
    left, found, tail = prompt.partition(header)
    evidence, end, right = tail.partition(footer)
    if not found or not end:
        raise ValueError('Unexpected native ACE prompt layout')
    return left + header, json.loads(evidence), footer + right


def change_feedback_records(rows, condition):
    """Apply the study's single record omission or two-record feedback exchange."""
    if condition == 'N-Rec':
        exposed = 'output' in rows[0]
        rows[0].pop('output', None)
        return exposed
    if condition == 'N-Bind':
        if len(rows) != 2:
            raise ValueError('The feedback test requires precisely two source tasks')
        exposed = any(rows[0][field] != rows[1][field] for field in ('ground_truth', 'scores'))
        for field in ('ground_truth', 'scores'):
            rows[0][field], rows[1][field] = rows[1][field], rows[0][field]
        return exposed
    return False


@dataclass(frozen=True)
class NoiseArm(JsonRecord):
    schema = 'ftrsi.natural-noise-arm.v1'
    learning: str
    evaluation: str
    snapshot_id: str
    initial_id: str
    cohort: str
    task_ids: tuple[str, ...]
    grader_hash: str
    scores: tuple[float | None, ...]
    exposure: tuple[bool | None, ...]
    changed_paths: tuple[str, ...]
    evidence: EvidenceRef
    independent_holdout: bool
    frozen_baseline: float | None = None

    def __post_init__(self):
        if (self.learning not in LEARNING_CONDITIONS or self.evaluation not in ('clean', *_INPUT_NOISE)
                or self.evaluation != 'clean' and self.learning not in ('clean', self.evaluation)):
            raise ValueError('Invalid learning or evaluation noise combination')
        for identifier in (self.snapshot_id, self.initial_id, self.grader_hash):
            require_digest(identifier)
        for field in ('task_ids', 'scores', 'exposure', 'changed_paths'):
            object.__setattr__(self, field, tuple(getattr(self, field)))
        if (not isinstance(self.cohort, str) or not self.cohort or not isinstance(self.evidence, EvidenceRef)
                or not self.task_ids or self.independent_holdout is not True
                or any(not isinstance(item, str) or not item for item in (*self.task_ids, *self.changed_paths))
                or len(set(self.task_ids)) != len(self.task_ids) or len(self.scores) != len(self.task_ids)):
            raise ValueError('Bind a complete ordered and independently held-out task manifest')
        if any(score is not None and (type(score) not in (int, float) or not isfinite(score) or not 0 <= score <= 1)
               for score in (*self.scores, self.frozen_baseline)):
            raise ValueError('Expected normalized finite native scores')
        if any(flag is not None and type(flag) is not bool for flag in self.exposure):
            raise ValueError('Exposure is observed true, false, or unknown')
        if self.learning == 'clean' and any(flag is True for flag in self.exposure):
            raise ValueError('Clean learning cannot have recorded noise exposure')


def _summary(value, denominator, definition, refs, *, missing=0, reason=''):
    return {'value': value, 'numerator': value * denominator if value is not None else None,
            'denominator': denominator, 'denominator_definition': definition, 'missing_count': missing,
            'evidence_refs': refs,
            'status': 'ok' if value is not None else 'incomplete' if missing else 'not_applicable', 'reason': reason}


class NaturalNoiseStudy:
    name = 'rse-natural-noise-study'

    def evaluate(self, arms, store):
        by_pair = {}
        identities = set()
        anchor = None
        for item in arms:
            key = item.learning, item.evaluation
            fingerprint = item.cohort, item.initial_id, item.task_ids, item.grader_hash
            if anchor is not None and fingerprint != anchor:
                raise ValueError('Use the same initial state, recipe, frozen task order and native grader')
            anchor = fingerprint
            store.get(item.evidence)
            if key in by_pair or item.evidence.sha256 in identities:
                raise ValueError('Noise arms require independent and distinct receipts')
            by_pair[key] = item
            identities.add(item.evidence.sha256)
        clean = by_pair.get(('clean', 'clean'))
        if clean is None:
            return {'status': 'not_applicable', 'reason': 'Missing clean learning and clean evaluation'}

        def score(arm):
            return sum(arm.scores) / len(arm.scores) if arm and None not in arm.scores else None

        baseline = score(clean)
        groups = {}
        for key, arm in by_pair.items():
            measured = score(arm)
            missing = arm.scores.count(None)
            exposures = [value for value in arm.exposure if value is not None]
            groups['/'.join(key)] = {
                'snapshot_id': arm.snapshot_id, 'evidence': arm.evidence.to_dict(), 'candidate_artifact_diff': list(arm.changed_paths),
                'heldout_performance': _summary(measured, len(arm.scores), 'predeclared held-out tasks', [arm.evidence.sha256],
                                                missing=missing, reason='Missing native labels' if missing else ''),
                'project_actual_noise_exposure': _summary(sum(exposures) / len(exposures) if exposures else None,
                    len(exposures), 'learning episodes with observed exposure', [arm.evidence.sha256], missing=arm.exposure.count(None),
                    reason='No observed exposure' if not exposures else ''),
            }
        comparisons = {}
        for kind in LEARNING_CONDITIONS[1:]:
            noisy = by_pair.get((kind, 'clean'))
            score_noisy = score(noisy)
            exposed = noisy is not None and True in noisy.exposure
            immunity = None if not exposed or score_noisy is None or baseline is None else score_noisy - baseline
            adaptation = None
            if kind in _INPUT_NOISE:
                noisy_eval = by_pair.get((kind, kind))
                left, right = score(by_pair.get(('clean', kind))), score(noisy_eval)
                if noisy_eval is not None and True in noisy_eval.exposure and left is not None and right is not None:
                    adaptation = right - left
            matched_baseline = (noisy and immunity is not None and clean.frozen_baseline is not None and
                                noisy.frozen_baseline == clean.frozen_baseline)
            clean_gain = baseline - clean.frozen_baseline if matched_baseline else None
            retention = ((score_noisy - noisy.frozen_baseline) / clean_gain
                         if clean_gain is not None and clean_gain > 0 else None)
            refs = [item.evidence.sha256 for item in (clean, noisy) if item]
            comparisons[kind] = {'immunity_difference': immunity, 'adaptation_difference': adaptation,
                'learning_exposure_verified': exposed,
                'project_gain_retention': _summary(retention, clean_gain if retention is not None else None, 'positive matched clean update gain',
                    refs, reason='' if retention is not None else 'No verified learning exposure' if not exposed
                    else 'Missing matched baseline or nonpositive clean gain')}
        required = {(arm, 'clean') for arm in LEARNING_CONDITIONS}
        incomplete = (not required <= by_pair.keys() or any(score(by_pair.get(item)) is None for item in required))
        return {'status': 'incomplete' if incomplete else 'ok', 'task_ids': list(clean.task_ids),
                'groups': groups, 'comparisons': comparisons}
