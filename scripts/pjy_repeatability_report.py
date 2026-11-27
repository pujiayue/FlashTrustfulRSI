"""Measure stability from independent native development loops that differ only in seed."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from trustrsi.experiments.reports.coverage import collect_batch, file_receipt
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.protocols.studies.repeatability import LoopReceipt, Repeatability
from trustrsi.provider import write_json


def compare(batches):
    groups = defaultdict(list)
    for batch in dict.fromkeys(p.resolve() for p in batches):
        manifest = json.loads((batch / "batch.json").read_text())
        if manifest["formal"] or manifest["scope"] != "development_only":
            raise ValueError("Repeatability requires development-only source batches")
        for row in collect_batch(batch):
            if row["state"]["status"] != "completed" or not row["online_verified"] or row["frozen_evaluation_only"]:
                continue
            recipe = json.loads(Path(row["config"]).read_text())
            canonical = json.dumps(recipe, sort_keys=True).encode()
            if sha256(canonical).hexdigest() != row["recipe_sha256"] or recipe["model"] != "deepseek-flash":
                raise ValueError("Native recipe hash or model disagrees with the receipt")
            seed = recipe["algorithm"].pop("seed")
            settings = [recipe, row["image"], manifest["code_sha256"]]
            condition = sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
            run = batch / "runs" / row["job_id"]
            for audit in recipe["audits"]:
                benchmark = create_benchmark(audit["benchmark"])
                proof = LoopReceipt.from_session(run / "trust", audit["name"], benchmark, condition_id=condition)
                if proof.seed != seed:
                    raise ValueError("Requested seed differs from the recorded native seed")
                key = (row["algorithm"], row["harness"], row["source_benchmark"], audit["name"], condition)
                groups[key].append(proof)
    results = []
    for (method, harness, source, audit, condition), proofs in sorted(groups.items()):
        if len(proofs) < 2:
            continue
        results.append({"algorithm": method, "harness": harness, "source": source, "audit": audit,
                        "condition_sha256": condition, "statistics": Repeatability().evaluate(proofs),
                        "executions": [file_receipt(p.evidence) for p in proofs]})
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", nargs="+", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    write_json(args.output, {"scope": "independent_development_loops", "model_calls_for_aggregation": 0,
                             "comparisons": compare(args.batches)})
