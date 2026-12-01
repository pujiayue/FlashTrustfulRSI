"""Attach explicitly requested passive replay receipts to a read-only coverage view."""

from pathlib import Path
from .coverage import file_receipt, read


USAGE_METRICS = frozenset(("t1-utility-cost", "t1-ordered-audit"))


def non_usage_values(component, value):
    if component == "t1-utility-cost":
        return {key: item for key, item in value.items() if key != "costs"}
    if component == "t1-ordered-audit":
        groups = {role: [{key: item for key, item in row.items() if key != "usage"} for row in rows]
                  for role, rows in value["groups"].items()}
        return {**value, "groups": groups}
    raise ValueError("Unexpected historical usage comparison")


def attach_passive_replays(attempts, indexes, *, skip_unmatched=False):
    """Attach sealed replays and optionally report sources invalidated by revalidation.

    ``skip_unmatched`` is intended only for rebuilding a longitudinal report after
    receipt validation becomes stricter.  Artifact corruption and conflicting
    metrics remain hard errors.
    """
    skipped = []
    sources = {
        Path(a["evidence"][0]["path"]).resolve(): a
        for a in attempts
        if a["state"]["status"] == "completed" and a.get("online_verified") and a["evidence"]
    }
    for index in indexes:
        for ref in read(index)["artifacts"]:
            if file_receipt(ref["path"]) != ref:
                raise ValueError("Passive replay artifact changed")
            replay = read(ref["path"])
            if (
                replay.get("scope") != "offline_regrade_and_metric_recalculation"
                or replay.get("model_calls") != 0
            ):
                raise ValueError("Expected a passive, zero-inference replay receipt")
            source = replay["source_result"]
            attempt = sources.get(Path(source["path"]).resolve())
            if attempt is None or attempt["evidence"][0]["sha256"] != source["sha256"]:
                if skip_unmatched:
                    skipped.append({"replay": ref, "source_result": source,
                                    "reason": "source_not_currently_completed_and_online_verified"})
                    continue
                raise ValueError("Passive replay does not match a completed online source")
            if any(attempt[k] != replay[k] for k in ("algorithm", "harness", "source_benchmark")):
                raise ValueError("Passive replay is for a different source combination")
            if set(replay["audits"]) != set(attempt["audits"]):
                raise ValueError("Audit role mismatch in passive replay")
            historical = replay.get("historical_metric_comparisons", {})
            if not historical.keys() <= attempt["audits"].keys():
                raise ValueError("Historical metric comparison references an unknown audit")
            for audit, values in replay["audits"].items():
                original = attempt["audits"][audit]
                if any(k in original and v != original[k] for k, v in values.items()):
                    raise ValueError("Conflicting sealed metric results")
                if not original.keys() <= values.keys():
                    raise ValueError("Original metrics missing from replay")
                comparisons = historical.get(audit, {})
                for key, comparison in comparisons.items():
                    if key not in USAGE_METRICS or key not in original:
                        raise ValueError("Unexpected historical metric comparison")
                    current = comparison["current"]
                    if current == original[key] or non_usage_values(key, current) != non_usage_values(key, original[key]):
                        raise ValueError("Historical usage comparison changed non-usage values")
                    attempt.setdefault("historical_usage_metrics", {}).setdefault(audit, {})[key] = {
                        "sealed": original[key], "sealed_usage_reader": comparison["sealed_usage_reader"],
                        "current_usage_reader": comparison["current_usage_reader"], "replay": ref,
                    }
                    original[key] = current
                    attempt.setdefault("replayed_metrics", {}).setdefault(audit, {})[key] = ref
                for key in values.keys() - original.keys():
                    original[key] = values[key]
                    attempt.setdefault("replayed_metrics", {}).setdefault(audit, {})[key] = ref
    return skipped


def attach_replay_differences(attempts, index):
    """Keep historical scores visible and flag only the measurements that changed."""
    report = read(index)
    if report.get('model_calls') != 0 or report.get('changes_original_score') is not False:
        raise ValueError('Expected a read-only metric comparison')
    indexed = {Path(a['evidence'][0]['path']).resolve(): a for a in attempts if a['evidence']}
    reference = file_receipt(index)
    for row in report['jobs']:
        if not row.get('diff_available'):
            continue
        source = row['original']
        attempt = indexed.get(Path(source['path']).resolve())
        if attempt is None or source['sha256'] != attempt['evidence'][0]['sha256']:
            raise ValueError('Metric comparison does not match the sealed source')
        component = row['component']
        for audit, differences in row['audits'].items():
            if component not in attempt['audits'].get(audit, {}):
                raise ValueError('Metric comparison references an unknown audit or component')
            if differences:
                attempt.setdefault('replay_disagreements', {}).setdefault(audit, {})[component] = reference
