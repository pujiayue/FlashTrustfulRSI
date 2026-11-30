"""Independently regrade BFCL's completed holdouts before resuming a control."""

from pathlib import Path

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .bfcl_receipts import _CHAT, _read, _require, _verify_rejected_tools, replay_simulator
from .bfcl_source_budget import BFCLBudgetTail


class BFCLOpenCodeAuditTail(BFCLBudgetTail):
    def __init__(self, run, target, receipt, manifest, role):
        self.role = role
        super().__init__(run, target, receipt, manifest, invocation=target.name)

    def verify(self, destination):
        _require(self.used, "The BFCL control did not reach its first unissued request")
        write_json(destination / "continued-bfcl-opencode-audit.json", self.proof)


def _verified_arm(run, benchmark, config, task, snapshots, audit, arm, receipt, ledger):
    role, repetition = arm
    suffix = "" if repetition == 1 else f"-rep{repetition}"
    stem = f"{audit}-{role}{suffix}"
    archive = run / "trust" / f"{stem}.json"
    row, = _read(archive)
    folder = run / "invocations" / f"{stem}-000001"
    files = tuple(folder / filename for filename in ("input.json", "process.json", "result.json"))
    inputs, process, saved = map(_read, files)
    document = saved["document"]
    snapshot = snapshots[role]["id"]
    episode = _read(receipt)
    event = episode["event"]
    official = [line for line in ledger if line[0].startswith(folder.name + "-")]
    count = process["inference_calls"]
    _require(
        not process["returncode"] and count > 0
        and [line[0] for line in official] == [f"{folder.name}-{i:04d}" for i in range(1, count+1)]
        and signature(inputs) == saved["input_sha256"] and document["status"] == row["status"] == "finished"
        and snapshot == inputs["snapshot_id"] == event["snapshot_id"]
        and event["task_id"] == task.task_id and event["task_checksum"] == task.metadata["task_checksum"]
        and row["task"] == native_adapter.records.task_record(task)
        and row["output"] == document["output"] and row["usage"] == document["usage"]
        and not episode["handoffs"]
        and row["messages"] == [row["messages"][0], *document["messages"], *episode["tools"], event],
        "The BFCL holdout must match its original snapshot and official evidence",
    )
    _verify_rejected_tools(process["wire_errors"], official, redacted_shell="bash")
    replay_simulator(benchmark, task, config, episode, inputs)
    return {"role": role, "repetition": repetition, "snapshot_id": snapshot, "evidence": archive.name,
            "sha256": digest(archive), "reused": False,
            "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in (*files, receipt)]}


def reconcile_bfcl_opencode_budget(run):
    run = Path(run).resolve()
    manifest = _read(run / "manifest.json")
    trust = run / "trust"
    audit, = manifest["audits"]
    name = audit["name"]
    config, = manifest["environments"]
    _require(
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"]) == (
            "bfcl", "modular_rsi", "opencode")
        and manifest["scope"] == "development_only" and manifest["model"] == "deepseek-flash"
        and not manifest["formal_data_used"] and not manifest["runs_formal_eval"] and not manifest.get("resume_from")
        and manifest.get("invocation_prefix", {}).get("extension", {}).get("bfcl_source_budget") is True
        and _read(run / "status.json")["status"] == "failed" and audit["benchmark"]["name"] == "bfcl"
        and config["name"] == "bfcl-native-runtime",
        "Expected the sealed ModularRSI OpenCode development control",
    )
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    membership = manifest["input_membership"]
    _require(membership[name] == [task.task_id]
             and all(task.task_id not in ids for ids in membership["source"].values()),
             "The BFCL audit must stay on the disjoint frozen task")
    receipts = [(p, data) for p in sorted((run / "environment-bfcl").glob("*.json"))
                if (data := _read(p)).get("event", data).get("task_id") == task.task_id]
    _require([x["status"] for _, x in receipts] == ["completed"] * 4 + ["failed"],
             "Expected four complete BFCL arms before the missing control")
    snapshots = _read(trust / "selection.json")["snapshots"]
    ledger = tuple(settled(run, "chat", _CHAT))
    arms = (("initial", 1), ("initial", 2), ("selected", 1), ("selected", 2))
    entries = [_verified_arm(run, benchmark, config, task, snapshots, name, arm, path, ledger)
               for arm, (path, _) in zip(arms, receipts[:-1], strict=True)]
    _require({x["evidence"] for x in entries} == {p.name for p in trust.glob(f"{name}-*.json")},
             "The BFCL continuation changed the audit schedule")
    role = f"{name}-frozen"
    target = run / "invocations" / f"{role}-000001"
    tail = BFCLOpenCodeAuditTail(run, target, receipts[-1][0], manifest, role)
    _require(len(tail.replies) == 1 and tail.inputs["snapshot_id"] == snapshots["initial"]["id"]
             and not receipts[-1][1]["tools"] and tail.task_id == task.task_id,
             "Expected only the sealed first control tool exchange")
    return {"schema": "trustrsi.reconciled-executions.v1", "reconciler": "bfcl-opencode-budget",
            "source": str(run), "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
            "audits": {name: {"task_ids": [task.task_id], "executions": entries}}, **tail.proof}, tail
