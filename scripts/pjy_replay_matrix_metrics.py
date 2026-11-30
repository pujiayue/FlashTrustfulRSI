"""Regrade sealed development rows and recompute passive metrics without inference."""

import argparse
import json
from pathlib import Path
from unittest.mock import patch

from trustrsi.core.registry import audit_plugins
from trustrsi.evidence.audit import load_audit_context
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.experiments.reports.coverage import collect_batch, file_receipt
from trustrsi.experiments.reports.replay import USAGE_METRICS, non_usage_values
from trustrsi.provider import write_json
from trustrsi.metrics.t1.efficiency import UtilityCostAudit
from trustrsi.metrics.t1.sequential import SequentialAudit

_USAGE_EVALUATORS = {item.name: item for item in (UtilityCostAudit, SequentialAudit)}
assert _USAGE_EVALUATORS.keys() == USAGE_METRICS
_HISTORICAL_USAGE_READERS = (
    ("canonical-fields-and-recorded-calls", {"canonical_only": True}),
    ("native-usage-before-pi-cache", {"count_pi_cache": False}),
)


def confirmed_metrics(computed, original, *, context=None, historical=None):
    """Verify sealed values and retain explicit comparisons across known readers."""
    values = json.loads(json.dumps(computed, allow_nan=False))
    for key, expected in original.items():
        actual = values[key]
        if key == "t1-transition":
            actual = dict(actual)
            for field in ("comparison_kind", "evolution_change_observed", "interpretation"):
                if field not in expected:
                    actual.pop(field, None)
        if key in _USAGE_EVALUATORS and actual != expected and context is not None:
            evaluator = _USAGE_EVALUATORS[key]()
            for reader, options in _HISTORICAL_USAGE_READERS:
                legacy = json.loads(json.dumps(evaluator.evaluate(context, **options), allow_nan=False))
                if legacy != expected or non_usage_values(key, actual) != non_usage_values(key, legacy):
                    continue
                if historical is not None:
                    historical[key] = {
                        "sealed_usage_reader": reader,
                        "current_usage_reader": "native-usage-aliases-and-recorded-calls",
                        "current": actual,
                    }
                actual = legacy
                break
        if actual != expected:
            raise ValueError(f"Recalculation differs from the sealed {key} result")
    return {**values, **original}


def replay(run, attempt, extra):
    manifest = json.loads((run / "manifest.json").read_text())
    names = list(dict.fromkeys([*manifest["evaluators"], *extra]))
    metrics = audit_plugins(names, run / "trust")
    audits = {}
    historical = {}
    for spec in manifest["audits"]:
        audit = spec["name"]
        benchmark = create_benchmark(spec["benchmark"])
        binding = manifest.get("resume_from", {})
        context = load_audit_context(
            run / "trust", audit, benchmark,
            recovery_binding=binding if binding.get("extend_audit_repeats") is True else None,
        )
        values = {m.name: m.evaluate(context) for m in metrics}
        original = attempt["audits"][audit]
        comparisons = {}
        audits[audit] = confirmed_metrics(values, original, context=context, historical=comparisons)
        if comparisons:
            historical[audit] = comparisons
    artifact = {
        "scope": "offline_regrade_and_metric_recalculation",
        "model_calls": 0,
        "source_result": file_receipt(run / "result.json"),
        "algorithm": attempt["algorithm"],
        "harness": attempt["harness"],
        "source_benchmark": attempt["source_benchmark"],
        "audits": audits,
    }
    if historical:
        artifact["historical_metric_comparisons"] = historical
    return artifact


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--batches", nargs="+", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--extra-metrics",
        nargs="+",
        default=[],
        help="Add named passive evaluators after verifying the original results",
    )
    p.add_argument(
        "--record-failures",
        action="store_true",
        help="Keep failures visible and continue with independent jobs",
    )
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    summary, failures = [], []
    with patch(
        "trustrsi.deepseek_debug.DeepSeekProvider._send",
        side_effect=AssertionError("Offline replay cannot call API"),
    ):
        for batch in dict.fromkeys(p.resolve() for p in args.batches):
            for attempt in collect_batch(batch):
                if attempt["state"]["status"] != "completed" or not attempt.get("online_verified"):
                    continue
                run = batch / "runs" / attempt["job_id"]
                try:
                    artifact = replay(run, attempt, args.extra_metrics)
                except Exception as error:
                    if not args.record_failures:
                        raise
                    failures.append(
                        {
                            "batch": str(batch),
                            "job_id": attempt["job_id"],
                            "error_type": type(error).__name__,
                            "reason": str(error)[:500],
                        }
                    )
                    continue
                target = args.output / (batch.name + "-" + attempt["job_id"] + ".json")
                write_json(target, artifact)
                summary.append(file_receipt(target))
    write_json(
        args.output / "summary.json",
        {"replayed": len(summary), "model_calls": 0, "artifacts": summary, "failures": failures},
    )
    print(json.dumps({"replayed": len(summary), "failed": len(failures), "model_calls": 0}))


if __name__ == "__main__":
    main()
