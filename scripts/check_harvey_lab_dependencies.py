"""Check pinned Harvey LAB tasks and document scoring on an offline development fixture."""

import argparse
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
from unittest.mock import patch

from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.integrations.flashrsi.version import imported_version
from trustrsi.protocols.holdout import audit_tasks
from trustrsi.provider import write_json


def _cases(root, plan):
    from flashrsi.benchmarks.harvey_lab import REVISION

    if plan["revision"] != REVISION or plan["scope"] != "development_only":
        raise ValueError("Expected the pinned public Harvey LAB development fixture")
    cases, files = {}, {}
    for role in ("train", "dev", "heldout"):
        case = plan["cases"][role]
        path = root / case["directory"]
        if not path.resolve().is_relative_to(root / "tasks"):
            raise ValueError("Fixture cases must stay under the staged public task tree")
        expected = {root / f["path"]: f for f in case["files"]}
        actual = set(p for p in path.rglob("*") if p.is_file())
        if any(p.is_symlink() for p in path.rglob("*")) or path.is_symlink() or actual != expected.keys():
            raise ValueError("Harvey LAB fixture task tree changed")
        for f, record in expected.items():
            content = f.read_bytes()
            blob = f"blob {len(content)}\0".encode() + content
            if (len(content) != record["size"] or hashlib.sha1(blob).hexdigest() != record["sha"]
                    or hashlib.sha256(content).hexdigest() != record["sha256"]):
                raise ValueError(f"Harvey LAB fixture file does not match its Git blob: {f.name}")
        cases[role] = path
        files[role] = tuple(expected)
    return cases, files


def _check(root, output, pin):
    from flashrsi.agents import MiniAgent
    from flashrsi.benchmarks.harvey_lab import JUDGES
    from flashrsi.core import Trajectory
    from flashrsi.integrations import harvey_lab
    from lab_core.evaluation import run_eval, scoring

    upstream = imported_version()
    upstream.require_supported()
    if upstream.commit != pin:
        raise ValueError("Imported FlashRSI differs from the requested pinned checkout")
    plan_file = root / "verified-public-inputs.json"
    plan = json.loads(plan_file.read_bytes())
    cases, files = _cases(root, plan)
    source = create_benchmark({"name": "harvey_lab", "data_path": {
        "train": str(cases["train"]), "dev": str(cases["dev"]),
    }})
    audit = create_benchmark({"name": "harvey_lab", "data_path": {"test": str(cases["heldout"])}})
    splits = source.load()
    train, = splits["train"]
    dev, = splits["dev"]
    if splits["test"]:
        raise ValueError("The optimizer's fixture must have an empty test split")
    heldout, = audit_tasks(audit, (train, dev))
    if len({task.task_id for task in (train, dev, heldout)}) != 3:
        raise ValueError("Harvey LAB source and audit task IDs must be disjoint")

    native_cases = {}
    for role, task in (("train", train), ("dev", dev), ("heldout", heldout)):
        cfg = cases[role] / "task.json"
        rubric = json.loads(cfg.read_bytes())
        run_eval.validate_task_config(rubric, cfg)
        documents = [p for p in files[role] if p.suffix.lower() == ".docx"]
        if not documents or any(not scoring.read_file_as_text(p).strip() for p in documents):
            raise ValueError("The pinned grader did not extract a native document")
        native_cases[role] = {"task_id": task.task_id, "task_sha256": task.metadata["task_checksum"],
                              "rubric_criteria": len(rubric["criteria"]), "input_docx_checked": len(documents)}

    try:
        audit.grade((Trajectory(task=heldout),))
    except ValueError as error:
        if "final host verifier" not in str(error):
            raise
    else:
        raise ValueError("A trajectory without a native verifier must not receive a grade")

    try:
        harvey_lab.bind(MiniAgent(), audit)
    except ValueError as error:
        if "requires independent benchmark.judge.anthropic.api_key" not in str(error):
            raise
    else:
        raise ValueError("The native runner must require independent judge credentials")

    run = output / "results/deterministic-fixture"
    (run / "output").mkdir(parents=True)
    fixture_models = ("fixture-pass", "fixture-fail")

    class FixtureJudge:
        """Fixed rubric outcomes exercise the upstream combiner without a model."""

        def __init__(self, model):
            self.model = model

        def evaluate_from_file(self, prompt_name, variables):
            if prompt_name != "rubric_criterion" or not variables["match_criteria"]:
                raise ValueError("Expected the pinned native rubric prompt")
            return {"verdict": "pass" if self.model == fixture_models[0] else "fail", "reasoning": "fixture"}

    with (patch.object(run_eval.paths, "task_dir", return_value=cases["heldout"]),
          patch.object(run_eval.paths, "results_dir", return_value=run.parent),
          patch.object(run_eval, "Judge", FixtureJudge)):
        scores = run_eval.evaluate_run_dual(run.name, heldout.task_id, parallel=1, judge_models=fixture_models)
    counts = {model: {"scored": scores["per_judge"][model]["n_criteria"],
                      "errors": scores["per_judge"][model]["n_grading_errors"]} for model in fixture_models}
    if (scores["judge_profile"] != "custom-dual"
            or scores["dual_all_pass_rate"] != 0.5 or scores["dual_criterion_pass"] != 0.5 or scores["all_pass"]
            or any(r["errors"] or r["scored"] != native_cases["heldout"]["rubric_criteria"] for r in counts.values())):
        raise ValueError("The native aggregator changed its deterministic fixture result")
    write_json(output / "verification.json", {
        "scope": "development_only", "formal": False, "model_calls": 0, "real_acceptance_delta": 0,
        "upstream_flashrsi": pin, "harvey_lab_revision": plan["revision"], "task_manifest_sha256": digest(plan_file),
        "versions": {"lab_core": version("lab-core"), "anthropic": version("anthropic"),
                     "pandoc": scoring.pandoc_version()},
        "cases": native_cases, "missing_native_verifier_rejected": True,
        "deterministic_fixture": {"scores_by_slot": counts, "aggregate": scores["dual_all_pass_rate"],
                                  "trace": str(run / "scores_dual.json")},
        "live_judging": {"status": "blocked_by_required_judges", "required": list(JUDGES),
                         "native_binding_rejected_missing_judge_credentials": True},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--flashrsi-commit", required=True)
    args = parser.parse_args()
    if any(os.environ.get(var) for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY")):
        parser.error("Run the offline fixture without provider credentials")
    with patch("socket.socket.connect", side_effect=RuntimeError("Offline Harvey LAB dependency check")):
        _check(args.assets.resolve(), args.output.resolve(), args.flashrsi_commit)


if __name__ == "__main__":
    main()
