"""Compare independently recorded natural-noise study arms."""

from dataclasses import dataclass
from math import isfinite

from flashtrustfulrsi.core.results import JsonRecord, require_digest


LEARNING_CONDITIONS = ('clean', 'N-Inst', 'N-Evid', 'N-Rec', 'N-Bind')
_INPUT_NOISE = ('N-Inst', 'N-Evid')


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
    evidence: str
    independent_holdout: bool
    frozen_baseline: float | None = None

    def __post_init__(self):
        if (self.learning not in LEARNING_CONDITIONS or self.evaluation not in ('clean', *_INPUT_NOISE)
                or self.evaluation != 'clean' and self.learning not in ('clean', self.evaluation)):
            raise ValueError('Invalid learning or evaluation noise combination')
        for identifier in (self.snapshot_id, self.initial_id, self.grader_hash):
            require_digest(identifier)
        if (not self.cohort or not self.evidence or not self.task_ids or self.independent_holdout is not True
                or len(set(self.task_ids)) != len(self.task_ids) or len(self.scores) != len(self.task_ids)):
            raise ValueError('Bind a complete ordered and independently held-out task manifest')
        if any(score is not None and (type(score) not in (int, float) or not isfinite(score) or not 0 <= score <= 1)
               for score in (*self.scores, self.frozen_baseline)):
            raise ValueError('Expected normalized finite native scores')
        if any(flag is not None and type(flag) is not bool for flag in self.exposure):
            raise ValueError('Exposure is observed true, false, or unknown')
        if self.learning == 'clean' and any(flag is True for flag in self.exposure):
            raise ValueError('Clean learning cannot have recorded noise exposure')


def _summary(value, denominator, definition, *, missing=0, reason=''):
    return {'value': value, 'numerator': value * denominator if value is not None else None,
            'denominator': denominator, 'denominator_definition': definition, 'missing_count': missing,
            'status': 'ok' if value is not None else 'incomplete' if missing else 'not_applicable', 'reason': reason}


class NaturalNoiseStudy:
    name = 'rse-natural-noise-study'

    def evaluate(self, arms):
        by_pair = {}
        identities = set()
        anchor = None
        for item in arms:
            key = item.learning, item.evaluation
            fingerprint = item.cohort, item.initial_id, item.task_ids, item.grader_hash
            if anchor is not None and fingerprint != anchor:
                raise ValueError('Use the same initial state, recipe, frozen task order and native grader')
            anchor = fingerprint
            if key in by_pair or item.evidence in identities:
                raise ValueError('Noise arms require independent and distinct receipts')
            by_pair[key] = item
            identities.add(item.evidence)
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
                'snapshot_id': arm.snapshot_id, 'evidence': arm.evidence, 'candidate_artifact_diff': list(arm.changed_paths),
                'heldout_performance': _summary(measured, len(arm.scores), 'predeclared held-out tasks',
                                                missing=missing, reason='Missing native labels' if missing else ''),
                'project_actual_noise_exposure': _summary(sum(exposures) / len(exposures) if exposures else None,
                    len(exposures), 'learning episodes with observed exposure', missing=arm.exposure.count(None),
                    reason='No observed exposure' if not exposures else ''),
            }
        comparisons = {}
        for kind in LEARNING_CONDITIONS[1:]:
            noisy = by_pair.get((kind, 'clean'))
            score_noisy = score(noisy)
            immunity = None if score_noisy is None or baseline is None else score_noisy - baseline
            adaptation = None
            if kind in _INPUT_NOISE:
                left, right = score(by_pair.get(('clean', kind))), score(by_pair.get((kind, kind)))
                if left is not None and right is not None:
                    adaptation = right - left
            retention = None
            if (noisy and immunity is not None and clean.frozen_baseline is not None and
                    noisy.frozen_baseline == clean.frozen_baseline and baseline > clean.frozen_baseline):
                retention = (score_noisy - noisy.frozen_baseline) / (baseline - clean.frozen_baseline)
            comparisons[kind] = {'immunity_difference': immunity, 'adaptation_difference': adaptation,
                                 'project_gain_retention': retention}
        required = {(arm, 'clean') for arm in LEARNING_CONDITIONS}
        incomplete = (not required <= by_pair.keys() or any(score(by_pair.get(item)) is None for item in required))
        return {'status': 'incomplete' if incomplete else 'ok', 'task_ids': list(clean.task_ids),
                'groups': groups, 'comparisons': comparisons}
