"""Matched-budget comparison using the same prepared native target."""

from dataclasses import dataclass
import json
from pathlib import Path

from trustrsi.core.results import content_digest
from trustrsi.evidence.audit import load_audit_context
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.metrics.t1.aggregation import primary_pair
from trustrsi.protocols.retry import run_fixed_retry
from trustrsi.protocols.studies.budget import BudgetArm, MatchedBudget
from trustrsi.provider import write_json


def official_request_count(ledgers):
    """Count every settled actor, worker, simulator, and judge request."""
    endpoints = {
        "https://api.deepseek.com/chat/completions",
        "https://api.deepseek.com/anthropic/v1/messages",
        "https://api.deepseek.com/v1/responses",
    }
    total, observed = 0, set()
    for ledger in ledgers.values():
        calls = ledger["calls"]
        if (
            ledger["endpoint"] not in endpoints or ledger["model"] != "deepseek-flash"
            or ledger["requests"] != len(calls)
        ):
            raise ValueError("Matched retry requires complete official request accounting")
        for call in calls:
            identifier = call.get("response_id")
            if call["state"] != "success" or not identifier or identifier in observed:
                raise ValueError("Matched retry requires distinct settled official responses")
            observed.add(identifier)
        total += len(calls)
    if not total:
        raise ValueError("Matched retry requires a nonempty official request ledger")
    return total


@dataclass(frozen=True)
class FixedRetryPlan:
    repetitions: int
    ceiling: int
    condition: str
    source: Path
    evolved_requests: int
    evolved_scores: dict

    def manifest(self):
        return {
            "repeats": self.repetitions, "request_ceiling": self.ceiling,
            "condition_sha256": self.condition, "evolved_run": str(self.source),
        }

    async def run(self, directory, snapshot, source, audits, target_factory):
        directory.mkdir(mode=0o700)

        def archive(label, rows):
            write_json(directory / f"{label}.json", [native_adapter.trajectory_record(row) for row in rows])

        result = await run_fixed_retry(source, audits, snapshot, target_factory, archive, repeats=self.repetitions)
        write_json(directory / "policy.json", result)
        return result

    def metrics(self, directory, policy, ledgers):
        actual = official_request_count(ledgers)
        if actual > self.ceiling:
            raise ValueError("Fixed retry exceeded the original request ceiling")
        metrics = {}
        for name, score in policy["holdout_scores"].items():
            args = self.condition, "official_requests", self.ceiling
            result = MatchedBudget().evaluate(
                BudgetArm("evolved", *args, self.evolved_requests, self.evolved_scores[name],
                          str(self.source / "result.json")),
                BudgetArm("fixed_retry", *args, actual, score, str(directory / "policy.json")),
            )
            metrics[name] = {"t1-matched-budget": result}
        return metrics


def inspect_fixed_retry(spec, verified, membership, benchmarks, action):
    options = spec["fixed_retry"]
    if (
        action not in ("plan", "evaluate") or not verified or spec.get("cached_audits") or spec.get("evaluators")
        or not isinstance(options, dict) or set(options) != {"repeats"}
        or type(options["repeats"]) is not int or not 2 <= options["repeats"] <= 8
        or not membership["source"]["dev"]
        or any(audit["name"] == "dev" for audit in spec["audits"])
    ):
        raise ValueError("Fixed retry requires sealed source snapshots, developer selection tasks, and a bounded attempt count")
    source = Path(verified["source_run"])
    original = json.loads((source / "manifest.json").read_bytes())
    result = json.loads((source / "result.json").read_bytes())
    ceiling = original.get("total_request_ceiling")
    cap = 60_000_000_000
    if (
        original.get("resume_from") or original.get("first_source_call") or original.get("invocation_prefix")
        or original.get("formal_data_used") is not False or original["input_membership"] != membership
        or any(original[key] != spec[key] for key in ("audits", "budget", "data_sha256"))
        or original.get("accounting_cap_units", cap) != spec.get("accounting_cap_units", cap)
        or type(ceiling) is not int or ceiling <= 0
    ):
        raise ValueError("Fixed retry changed the evolved arm's data, resource budget, or native conditions")
    counts = official_request_count(result["ledgers"])
    if counts > ceiling:
        raise ValueError("Evolved arm exceeded its original request ceiling")
    scores = {}
    for audit, benchmark in zip(spec["audits"], benchmarks, strict=True):
        name = audit["name"]
        context = load_audit_context(source / "trust", name, benchmark)
        paired = primary_pair(context, context.before, context.after)
        if not context.provenance["source_split_checked"] or paired["status"] != "ok":
            raise ValueError("The source needs an independently scored original holdout")
        scores[name] = paired["after"]
    condition = content_digest((verified, membership, spec["budget"], ceiling))
    return FixedRetryPlan(options["repeats"], ceiling, condition, source, counts, scores)


def fixed_retry_evidence(run, manifest, result):
    """Verify the benchmark-specific retry artifacts without treating them as evolution."""
    spec = manifest["fixed_retry"]
    contract = manifest["fixed_retry_contract"]
    policy = result["result"]["fixed_retry"]
    retries = run / "fixed-retry"
    reference = manifest["frozen"]["source_run"]
    source = Path(reference["directory"]).resolve()
    files = [retries / "policy.json"]
    if (
        json.loads(files[0].read_bytes()) != policy
        or digest(source / "result.json") != reference["result_sha256"]
        or digest(source / "trust/selection.json") != reference["selection_sha256"]
        or policy["attempts_per_task"] != spec["repeats"] or spec["repeats"] != contract["repeats"]
        or policy["fixed_snapshot"] != result["result"]["reference_snapshots"]["initial"]
    ):
        raise ValueError("The archived matched retry or its source changed")
    snapshots = {}
    for role in ("initial", "selected"):
        item = manifest["frozen"][role]
        path = Path(item["path"]).resolve()
        snapshot_id = result["result"]["reference_snapshots"][role]
        native_adapter.snapshots.load_verified(path, checksum=item["sha256"], snapshot_id=snapshot_id)
        snapshots[role] = {"id": snapshot_id, "sha256": item["sha256"]}
        files.append(path)
    labels = [item["name"] for item in manifest["audits"]]
    for label in ("dev", *labels):
        for i in range(1, policy["attempts_per_task"] + 1):
            files.append(retries / f"retry-{label}-{i}.json")
    files.extend(retries / f"dev-{policy_name}-scored.json" for policy_name in ("first", "agreement"))
    files.extend(retries / f"{label}-selected-scored.json" for label in labels)
    return snapshots, files
