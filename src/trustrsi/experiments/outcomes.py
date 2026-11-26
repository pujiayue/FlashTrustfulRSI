"""Summarize selected component outputs without treating undefined ratios as failures."""

from collections.abc import Mapping

from trustrsi.core.results import json_value


def result_issues(value, path=()):
    """Return failed leaf/parent statuses, including legacy nested metric mappings.

    `not_applicable` is intentionally not a failure (e.g. no prior successes).
    Inspect component outputs only, never raw trajectories or historical receipts.
    """
    value = json_value(value)
    if isinstance(value, Mapping):
        if value.get('status') in ('invalid', 'blocked', 'incomplete', 'execution_error', 'missing_metric'):
            return [{'path': list(path), 'status': value['status'],
                     'reason': value.get('reason', value.get('reasons', ''))}]
        return [issue for key, child in value.items()
                for issue in result_issues(child, (*path, key))]
    if isinstance(value, list):
        return [issue for index, child in enumerate(value)
                for issue in result_issues(child, (*path, index))]
    return []


def audit_outcome(audits):
    """Completed execution is not successful validation when a selected metric fails."""
    issues = result_issues(audits)
    return {'status': 'incomplete' if issues else 'completed', 'metric_issues': issues}
