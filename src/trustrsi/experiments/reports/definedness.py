"""Distinguish a correctly undefined ratio from missing evaluation evidence."""

import json
from math import isclose, isfinite
from pathlib import Path

from trustrsi.evidence.provenance import digest
from trustrsi.gates.statistical import sage_statistics
from trustrsi.metrics.t1.evolution_validity import TransitionAudit
from trustrsi.metrics.t1.gate_audit import PromotionObservation, TrustAudit, SageAudit


def verified_empty_trust_ratio(component, value):
    """Recompute TRUST counts before accepting an empty-denominator diagnostic.

    Callers still require a completed, provider-verified run and a matched native
    decision. This checks arithmetic only; it never supplies missing decisions,
    independent scores, or a numeric value for an undefined ratio.
    """
    if component != TrustAudit.name or not isinstance(value, dict) or value.get('status') != 'ok':
        return False
    try:
        ids = value['decision_ids']
        if 'comparisons' in value:
            if value.get('audit_scope') != 'independently_graded_checkpoint_promotions':
                return False
            observations = tuple(PromotionObservation(row['decision_id'], True, row['independent_delta'])
                                 for row in value['comparisons'])
        else:
            identity, = ids
            observations = (PromotionObservation(identity, value['native_accepted'], value['independent_delta']),)
        expected = TrustAudit().evaluate(observations, tolerance=value['tolerance'])
        fields = ('empirical_fer', 'empirical_ter', 'decision_ids', 'tolerance', 'scope')
        if not observations or any(value[field] != expected[field] for field in fields):
            return False
        for name in ('empirical_fer', 'empirical_ter'):
            rate = value[name]
            if (any(type(rate[key]) is not int for key in ('numerator', 'denominator', 'missing_count'))
                    or (rate['value'] is not None and type(rate['value']) not in (int, float))):
                return False
        rates = (expected['empirical_fer'], expected['empirical_ter'])
        return (any(rate['status'] == 'not_applicable' for rate in rates)
                and all(rate['missing_count'] == 0 and (
                    rate['status'] == 'ok' or (
                        rate['status'] == 'not_applicable' and rate['numerator'] == rate['denominator'] == 0
                        and rate['value'] is None and rate['reason'] == 'Empty denominator')) for rate in rates))
    except (KeyError, TypeError, ValueError):
        return False


def verified_empty_sage_ratio(component, value):
    """Check the zero-incumbent-success case without inventing regression=0."""
    if component != SageAudit.name or not isinstance(value, dict) or value.get('status') != 'ok':
        return False
    try:
        ids, count = value['task_ids'], value['denominator']
        if (not isinstance(ids, (list, tuple)) or type(count) is not int or count < 1 or len(ids) != count
                or any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != count
                or any(type(value[name]) is not int or value[name] < 0 for name in ('wins', 'losses', 'ties'))
                or value['losses'] or value['wins'] + value['ties'] != count
                or any(type(value[name]) not in (int, float) or not isfinite(value[name])
                       for name in ('penalty', 'weighted_gain', 'p_value'))
                or value['penalty'] != 1):
            return False
        rate = value['regression']
        if (any(type(rate[name]) is not int or rate[name] != 0 for name in ('numerator', 'denominator', 'missing_count'))
                or rate['value'] is not None):
            return False
        expected = sage_statistics((1,) * value['wins'] + (0,) * value['ties'], 0, value['penalty'])
        return all(value[name] == observed for name, observed in expected.items())
    except (KeyError, TypeError, ValueError):
        return False


def verified_empty_transition_ratio(component, value):
    """Recognize an empty regression population with a complete paired control."""
    if component != TransitionAudit.name or not isinstance(value, dict):
        return False
    try:
        gain = value['gain']
        noise = value['no_update_noise']
        rate = value['binary_regression']
        role = value['regression_from']
        previous = gain if role == 'initial' else value['checkpoints_vs_initial'][role]
        prior_score = previous['before' if role == 'initial' else 'after']
        scores = noise['frozen_scores']
        frozen = noise['frozen_executions']
        if (gain['status'] != 'ok' or gain['higher_is_better'] is not True or previous['status'] != 'ok'
                or type(gain['pairs']) is not int or gain['pairs'] < 1 or previous['pairs'] != gain['pairs']
                or type(prior_score) not in (int, float) or prior_score != 0
                or rate['status'] != 'not_applicable' or rate['task_ids'] or rate['value'] is not None
                or any(type(rate[k]) is not int or rate[k] != 0 for k in ('numerator', 'denominator'))
                or noise['status'] != 'ok' or noise['diagnostic_only'] is not True
                or not isinstance(scores, (list, tuple)) or type(frozen) is not int or frozen < 1
                or len(scores) != frozen + 1 or scores[0] != gain['before']
                or any(type(score) not in (int, float) or not isfinite(score) for score in
                       (*scores, gain['before'], gain['after'], gain['delta']))):
            return False
        delta = gain['after'] - gain['before']
        excess = gain['delta'] - (scores[-1] - gain['before'])
        band = max(scores) - min(scores)
        return (isclose(gain['delta'], delta, abs_tol=1e-12) and noise['range'] == band
                and isclose(noise['gain_minus_frozen_gain'], excess, abs_tol=1e-12)
                and noise['above_observed_range'] is (noise['gain_minus_frozen_gain'] > band))
    except (KeyError, TypeError, ValueError):
        return False


def verified_empty_ratio(component, value):
    validators = {
        TrustAudit.name: verified_empty_trust_ratio,
        SageAudit.name: verified_empty_sage_ratio,
        TransitionAudit.name: verified_empty_transition_ratio,
    }
    validator = validators.get(component)
    return bool(validator and validator(component, value))


def attach_definedness_replays(attempts, indexes):
    """Attach fresh native regrades without changing an archived metric value."""
    sources = {Path(a['evidence'][0]['path']).resolve(): a for a in attempts
               if a['state']['status'] == 'completed' and a.get('online_verified') and a['evidence']}

    def checked(ref):
        path = Path(ref['path'])
        if digest(path) != ref['sha256']:
            raise ValueError('Definedness replay artifact changed')
        return json.loads(path.read_bytes())

    for index in indexes:
        document = json.loads(Path(index).read_bytes())
        if (document.get('scope') != 'read_only_native_regrade_and_metric_recalculation'
                or document.get('model_calls') != 0 or document.get('metric_values_changed') is not False):
            raise ValueError('Expected a zero-call native definedness replay')
        checked(document['source_coverage'])
        for row in document['results']:
            proof = checked(row['replay'])
            if proof != {key: value for key, value in row.items() if key != 'replay'}:
                raise ValueError('Definedness replay and index differ')
            checked(proof['source_result']); checked(proof['source_manifest'])
            component = proof.get('component', TrustAudit.name)
            attempt = sources.get(Path(proof['source_result']['path']).resolve())
            if (attempt is None or attempt['evidence'][0] != proof['source_result']
                    or any(attempt[key] != proof[key] for key in ('algorithm', 'harness', 'source_benchmark'))
                    or attempt['audit_benchmarks_by_name'].get(proof['audit']) != proof['benchmark']
                    or attempt['audits'][proof['audit']].get(component) != proof['statistics']
                    or proof.get('model_calls') != 0
                    or not verified_empty_ratio(component, proof['statistics'])):
                raise ValueError('Definedness replay does not match a completed independent audit')
            for ref in proof['evidence']:
                checked(ref)
            attempt.setdefault('definedness_replays', {}).setdefault(proof['audit'], {})[component] = row['replay']
