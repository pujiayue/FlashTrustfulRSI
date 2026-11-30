"""Recover a sealed two-task Retail audit without contacting any model."""

import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.protocols.holdout import audit_tasks
from .tau2 import TauRetailEnvironment
from .tau_source import _RecordedRole
from trustrsi.provider import write_json


def read(path):
    return json.loads(path.read_bytes())


def _supports_native_recovery(spec):
    return spec["source"]["name"] == "tau2" and (
        spec["harness"] == "opencode" or (spec["harness"], spec["algorithm"]["name"]) == ("pi", "meta_harness")
    )


class _ArchivedJudge(_RecordedRole):
    def __init__(self, rows, budget, failed_call, criterion):
        super().__init__(rows, budget)
        self.failed_call = failed_call
        self.criterion = criterion
        self.normalized = False

    def invoke(self, protocol, body, request_id):
        reply = super().invoke(protocol, body, request_id)
        if request_id != self.failed_call:
            return reply
        choice, = reply["choices"]
        observed = json.loads(choice["message"]["content"])
        assert (
            set(observed) == {"reasoning", "metExpectation", "expectedOutcome"}
            and observed["expectedOutcome"] == self.criterion
            and type(observed["metExpectation"]) is bool
            and isinstance(observed["reasoning"], str)
            and self.criterion in body["messages"][-1]["content"]
        ), "Archived judge did not return exactly one identified verdict"
        self.normalized = True
        return {
            **reply,
            "choices": [{
                **choice,
                "message": {
                    **choice["message"],
                    "content": json.dumps({"results": [observed]}, ensure_ascii=False),
                },
            }],
        }


async def main(source, output):
    endpoint = "https://api.deepseek.com/chat/completions"
    spec = read(source / "manifest.json")
    audit, = spec["audits"]
    assert (
        _supports_native_recovery(spec)
        and spec["scope"] == "development_only" and not spec["runs_formal_eval"]
        and spec["upstream_commit"] == native_adapter.version(require_supported=True).commit
    )
    snapshot = read(source / "trust/selection.json")["snapshots"]["initial"]["id"]
    bench = create_benchmark(audit["benchmark"])
    tasks = audit_tasks(bench)
    task_ids = [task.task_id for task in tasks]
    replays = [
        (receipt, row)
        for receipt in sorted((source / "environment-tau2-retail").glob("*.json"))
        if (row := read(receipt))["task_id"] in task_ids
    ]
    assert (
        read(source / "status.json")["error"]
        == "τ independent judge observations do not cover the native rubric"
        and not list((source / "trust").glob(f"{audit['name']}-*.json"))
        and [row["task_id"] for _, row in replays] == task_ids
        and all(row["snapshot_id"] == snapshot for _, row in replays)
        and [row["status"] for _, row in replays] == ["completed"] * (len(tasks) - 1) + ["failed"]
    ), "Expected one interrupted initial Retail audit"
    sequences = [int(path.stem) for path, _ in replays]
    assert sequences == list(range(sequences[0], sequences[-1] + 1))
    failed, prior = replays[-1]
    assert (
        prior["expected_assertions"] == prior["role_calls"]["judge"] == 1
        and prior["graded_assertions"] == 0 and not prior["inference_failures"]
        and prior["child_exit"] == 0 and not prior["timeout"]
    ), "The saved run did not fail solely at the independent rubric"
    criterion, = TauRetailEnvironment.row(tasks[-1])["evaluation_criteria"]["nl_assertions"]
    target_calls = tuple(settled(source, "chat", endpoint))
    output.mkdir(mode=0o700)
    service = TauRetailEnvironment(SimpleNamespace(
        directory=output, native_benchmarks=[bench], config=spec["environments"][0],
    ))
    service.prepare(tasks)
    service.sequence = sequences[0] - 1
    roles = {}
    for name in ("simulator", "judge"):
        prefixes = tuple(f"tau2-{sequence}-{name}-" for sequence in sequences)
        rows = [row for row in settled(source, name, endpoint) if row[0].startswith(prefixes)]
        assert len(rows) == sum(row["role_calls"].get(name, 0) for _, row in replays)
        if name == "judge":
            judge = _ArchivedJudge(rows, spec["budget"]["per_call_output"], f"tau2-{sequences[-1]}-judge-1", criterion)
            roles[name] = judge
        else:
            roles[name] = _RecordedRole(rows, spec["budget"]["per_call_output"])
    invocations = sorted((source / "invocations").glob(f"{audit['name']}-initial-*"))
    pending = iter(invocations)
    witnesses = []

    async def run_turn(prompt):
        invocation = next(pending)
        paths = [invocation / name for name in ("input.json", "process.json", "result.json")]
        inputs, process, result = map(read, paths)
        doc = result["document"]
        count = sum(row[0].startswith(invocation.name + "-") for row in target_calls)
        assert (
            inputs["snapshot_id"] == snapshot
            and inputs.get("original_prompt", inputs["prompt"]) == prompt
            and signature(inputs) == result["input_sha256"]
            and doc["status"] == "finished" and not process["wire_errors"]
            and not process["returncode"] and process["inference_calls"] == count > 0
        ), invocation.name
        witnesses.extend({"path": str(path.relative_to(source)), "sha256": digest(path)} for path in paths)
        return native_adapter.records.decode(
            {key: value for key, value in doc.items() if key != "task"}, task=None,
        )

    agent = SimpleNamespace(name=spec["harness"], snapshot=SimpleNamespace(id=snapshot), run=run_turn)
    records = []
    for task in tasks:
        trajectory = await service.run(agent, task, host_simulator=roles["simulator"], host_judge=judge)
        records.append(replace(trajectory, task=task))
    assert next(pending, None) is None and all(not role.rows for role in roles.values())
    assert judge.normalized
    for path, before in replays[:-1]:
        assert read(output / path.relative_to(source)) == before
    scored = bench.grade(tuple(records))
    if tuple(row.task for row in scored) != tasks:
        raise ValueError("Native Retail scoring changed recovered task order")
    records = [native_adapter.trajectory_record(row) for row in scored]
    write_json(output / "trajectories.json", records)
    write_json(output / "result.json", {
        "source": str(source), "original_failure_sha256": digest(failed),
        "snapshot_id": snapshot, "task_ids": [task.task_id for task in tasks],
        "model_calls": 0, "target_turns": len(invocations), "target_witnesses": witnesses,
        "native_rewards": [record["messages"][-1]["reward"] for record in records],
        "normalized_reply": judge.failed_call,
        "trajectory_sha256": digest(output / "trajectories.json"),
    })


def recover_initial_audit(source, manifest):
    """Verify archived turns before caching the incomplete initial audit."""
    if not _supports_native_recovery(manifest):
        raise ValueError("Unsupported Retail audit recovery")
    audit, = manifest["audits"]
    benchmark = create_benchmark(audit["benchmark"])
    tasks = audit_tasks(benchmark)
    environment = {
        key: os.environ[key]
        for key in ("PATH", "PYTHONPATH", "LANG", "LC_ALL")
        if key in os.environ
    }
    environment["PYTHONNOUSERSITE"] = "1"
    with TemporaryDirectory(prefix="trustrsi-retail-audit-") as scratch:
        replay = Path(scratch) / "witness"
        process = subprocess.run(
            [sys.executable, "-m", __name__, str(source), str(replay)],
            env=environment, capture_output=True, text=True, timeout=180, cwd=scratch,
        )
        if process.returncode:
            raise ValueError("Sealed Retail judgments could not be reproduced")
        proof = read(replay / "result.json")
        path = replay / "trajectories.json"
        if digest(path) != proof["trajectory_sha256"] or proof["model_calls"] != 0:
            raise ValueError("Recovered Retail audit receipt differs")
        rows = tuple(
            native_adapter.records.decode({key: value for key, value in record.items() if key != "task"}, task=task)
            for record, task in zip(read(path), tasks, strict=True)
        )
    return {(audit["name"], "initial", 1): rows}, proof


if __name__ == "__main__":
    asyncio.run(main(*(Path(argument).resolve() for argument in sys.argv[1:])))
