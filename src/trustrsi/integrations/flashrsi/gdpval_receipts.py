"""Reconcile GDPVal final artifacts and reopen only the unbilled frozen rollout."""

import json
from pathlib import Path
import re
from types import SimpleNamespace

from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.final_answer import SourceBudgetTail
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.protocols.frozen import execution_plan
from trustrsi.provider import write_json

from .gdpval import GDPValWordEnvironment, rubric_score


_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _invocation(root, stem, snapshot):
    folder = root / "invocations" / f"{stem}-000001"
    files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
    inputs, proc, record = map(_read, files)
    if (record["input_sha256"] != signature(inputs) or inputs["snapshot_id"] != snapshot
            or proc["returncode"] or inputs["editing"] or record["document"]["edited_files"] is not None):
        raise ValueError("GDPVal native invocation differs from its sealed task or snapshot")
    return files, inputs, proc, record["document"]["native_result"]


def _stable_offline_install_observation(request):
    """Ignore only the process address in the observed DNS failure of a sandboxed tool."""
    calls = set()
    messages = []
    for row in request["messages"]:
        if row["role"] == "assistant":
            for call in row.get("tool_calls") or ():
                function = call["function"]
                if (
                    function["name"] == "shell" and json.loads(function["arguments"])
                    == {"command": "pip install python-docx 2>&1 | tail -3"}
                ):
                    calls.add(call["id"])
        elif row["role"] == "tool" and row.get("tool_call_id") in calls:
            tool = json.loads(row["content"])
            output = tool["output"]
            if "Temporary failure in name resolution" in output:
                stable = re.sub(r"(<pip\._vendor\.urllib3\.connection\.HTTPSConnection object at )0x[0-9a-f]+(?=>)",
                                r"\1<address>", output)
                if stable != output:
                    row = {**row, "content": json.dumps({**tool, "output": stable}, sort_keys=True)}
        messages.append(row)
    return {**request, "messages": messages}


class _GDPValBudgetTail(SourceBudgetTail):
    @staticmethod
    def matches_request(current, archived):
        return _stable_offline_install_observation(current) == _stable_offline_install_observation(archived)


class GDPValAuditTail:
    def __init__(self, run, role, files, count):
        self.role = role
        self.invocation = files[0].parent.name
        self.planned = _read(files[0])
        self.tails = {self.invocation: _GDPValBudgetTail(run, files[0].parent, count)}
        self.request_sha256 = digest(files[0])

    def take(self, output, payload):
        config = {**payload["config"], "source_dir": self.planned["config"]["source_dir"]}
        if output.name != self.invocation or {**payload, "config": config} != self.planned:
            raise ValueError("GDPVal continuation changed its frozen target or submission instruction")

    def verify(self, directory):
        tail = self.tails[self.invocation]
        if not tail.resumed:
            raise ValueError("GDPVal did not continue the verified unbilled frozen request")
        write_json(directory / "continued-gdpval-audit.json", {
            "role": self.role, "invocation_sha256": self.request_sha256,
            **tail.witness(f"{self.invocation}-{len(tail.replies) + 1:04d}"),
        })


def reconcile_gdpval_audit(run):
    run = Path(run).resolve()
    manifest = _read(run / "manifest.json")
    state = _read(run / "status.json")
    trust = run / "trust"
    audit, = manifest["audits"]
    config, = manifest["environments"]
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        != ("evoagentbench-gdpval-subset", "opro", "miniagent")
        or audit["benchmark"]["name"] != manifest["source"]["name"] or config["name"] != "gdpval-word-rubric"
        or manifest["model"] != "deepseek-flash" or manifest["formal_data_used"] or manifest["runs_formal_eval"]
        or manifest["scope"] != "development_only" or manifest.get("resume_from")
        or state["status"] != "failed" or state["error"] != "GDPVal native target did not finish the Word submission"
    ):
        raise ValueError("Expected a terminal OPRO GDPVal development audit with an unbilled frozen arm")
    name = audit["name"]
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    if manifest["input_membership"][name] != [task.task_id] or task.task_id in {
        item for items in manifest["input_membership"]["source"].values() for item in items
    }:
        raise ValueError("GDPVal holdout membership changed")
    env = GDPValWordEnvironment(SimpleNamespace(directory=run, config=config, native_benchmarks=(bench,)))
    env.prepare((task,))
    actors = tuple(settled(run, "chat", _CHAT))
    judges = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _CHAT)}
    if len(actors) != manifest["budget"]["requests"] or len(judges) != 6:
        raise ValueError("GDPVal original budget or judge ledger does not match its sealed audit")
    schedule = AuditSchedule(**manifest["audit_schedule"])
    snapshots = _read(trust / "selection.json")["snapshots"]
    checkpoints = {int(role[11:]): value for role, value in snapshots.items() if role.startswith("checkpoint-")}
    roles = [(role, rep, record["id"], f"{name}-{role}" + (f"-rep{rep}" if rep > 1 else ""))
             for role, total, record in execution_plan(schedule, snapshots["initial"], snapshots["selected"], checkpoints)
             for rep in range(1, total + 1)]
    (*finished, (role, _, snapshot, stem)) = roles
    if role != "frozen" or len(finished) != 4 or {p.stem for p in trust.glob(f"{name}-*.json")} != {
        item[-1] for item in finished
    }:
        raise ValueError("GDPVal audit must have four sealed comparison arms and only one missing frozen arm")
    entries = []
    for completed_role, rep, snapshot_id, completed_stem in finished:
        archive = trust / f"{completed_stem}.json"
        row, = _read(archive)
        files, _, process, native = _invocation(run, completed_stem, snapshot_id)
        attribution, *messages, event = row["messages"]
        path = Path(event["artifact"]).resolve()
        if not path.is_relative_to(env.root) or digest(path) != event["artifact_sha256"]:
            raise ValueError("GDPVal saved Word deliverable does not match its judge evidence")
        judge_request, grade = judges.pop(event["judge_response_id"])
        actor = [r for r in actors if r[0].startswith(files[0].parent.name + "-")]
        if (
            process["inference_calls"] != len(actor) or not actor or native["stop_reason"] != "completed"
            or attribution["snapshot_id"] != snapshot_id or row["task"] != native_adapter.records.task_record(task)
            or row["status"] != "finished" or messages != native["messages"] or row["output"] != native["answer"]
            or event["snapshot_id"] != snapshot_id or event["task_id"] != task.task_id
            or judge_request["messages"] != env.grading_messages(task, path)
            or rubric_score(grade["choices"][0]["message"]["content"]) != event["rubric_score"]
        ):
            raise ValueError("GDPVal saved audit differs from the native execution or independent rubric")
        entries.append({"role": completed_role, "repetition": rep, "snapshot_id": snapshot_id,
                        "evidence": archive.name, "sha256": digest(archive), "reused": False,
                        "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in (*files, path)]})
    files, _, process, interrupted = _invocation(run, stem, snapshot)
    count = process["inference_calls"] - 1
    if "'message': 'BudgetExceeded'" not in interrupted["stop_reason"] or count < 1 or len(judges) != 2:
        raise ValueError("Expected one unbilled GDPVal target call and no frozen-arm judge")
    tail = GDPValAuditTail(run, stem, files, count)
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "gdpval-budget", "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
        "gdpval_audit_tail": {"role": stem, "invocation_sha256": tail.request_sha256, "settled_requests": count},
    }, tail
