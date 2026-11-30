"""Continue the pending MiniAgent rollout on the frozen localized algebra task."""

import json
from pathlib import Path
import re

from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.final_answer import SourceBudgetTail
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .swe_claude_audit import software_witnesses


_WORKDIR_LISTING_COMMAND = 'ls -la; pwd; find / -name common.py -path "*matrices*" 2>/dev/null | head'
_WORKDIR_DATE = re.compile(
    r"(?m)^(d[rwxst-]{9}\s+\d+\s+(?:nobody\s+nogroup|root\s+root)\s+\d+\s+)"
    r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}(?= \.{1,2}$)"
)


def _read(path):
    return json.loads(path.read_bytes())


def _invocation(run, name, snapshot):
    directory = run / "invocations" / f"{name}-000001"
    paths = tuple(directory / file for file in ("input.json", "process.json", "result.json"))
    inputs, process, outcome = map(_read, paths)
    document = outcome["document"]
    if (inputs["snapshot_id"] != snapshot or inputs["editing"] or inputs.get("environment") is not None
            or outcome["input_sha256"] != signature(inputs) or process["returncode"]
            or document["edited_files"] is not None):
        raise ValueError("Localized MiniAgent rollout differs from its sealed input")
    return paths, inputs, process, document["native_result"]


def _workspace_listing(request):
    """Ignore only the fresh container directory timestamps from the recorded listing."""
    listings = {
        call["id"] for message in request["messages"] if message["role"] == "assistant"
        for call in message.get("tool_calls") or ()
        if call["function"]["name"] == "shell"
        and json.loads(call["function"]["arguments"]) == {"command": _WORKDIR_LISTING_COMMAND}
    }
    messages = []
    for message in request["messages"]:
        if message["role"] == "tool" and message["tool_call_id"] in listings:
            result = json.loads(message["content"])
            output = result["output"]
            if (result["exit_code"] == 0 and not result["timed_out"] and not result["truncated"]
                    and output.startswith("total 0\n") and output.endswith("\n/tmp/task\n")):
                result["output"] = _WORKDIR_DATE.sub(r"\1<directory time>", output)
                message = {**message, "content": json.dumps(result)}
        messages.append(message)
    return {**request, "messages": messages}


class _LocalizedBudgetTail(SourceBudgetTail):
    @staticmethod
    def matches_request(current, archived):
        return _workspace_listing(current) == _workspace_listing(archived)


class SweMiniBudgetAudit:
    """Replay the archive only in the pending role and verify the new final answer."""

    def __init__(self, run, role, files, count):
        self.role = role
        self.original = _read(files[0])
        self.invocation = files[0].parent.name
        self.tail = _LocalizedBudgetTail(run, files[0].parent, count)
        self.tails = {self.invocation: self.tail}

    def take(self, directory, payload):
        original_config = self.original["config"]
        rebased = {**payload, "config": {**payload["config"], "source_dir": original_config["source_dir"]}}
        if directory.name != self.invocation or rebased != self.original:
            raise ValueError("The pending MiniAgent audit changed its snapshot or task")

    def verify(self, directory):
        run = directory.parent
        invocation = run / "invocations" / self.invocation
        count = _read(invocation / "process.json")["inference_calls"] - len(self.tail.replies)
        self.tail.verify_closed(run, invocation, count)
        next_id = f"{self.invocation}-{len(self.tail.replies) + 1:04d}"
        write_json(directory / "continued-swe-mini-audit.json", self.tail.witness(next_id))


def reconcile_swe_mini_audit(run):
    run = Path(run).resolve()
    manifest = _read(run / "manifest.json")
    state = _read(run / "status.json")
    audit, = manifest["audits"]
    trust = run / "trust"
    name = audit["name"]
    schedule = AuditSchedule(**manifest.get("audit_schedule", {
        "frozen_repeats": int(manifest.get("frozen_control", False)),
    }))
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        != ("evoagentbench-software-subset", "evoprompt", "miniagent")
        or audit["benchmark"]["name"] != manifest["source"]["name"]
        or manifest["scope"] != "development_only" or manifest["formal_data_used"]
        or manifest["runs_formal_eval"] or manifest["model"] != "deepseek-flash" or manifest.get("resume_from")
        or schedule != AuditSchedule(frozen_repeats=1)
        or state["status"] != "failed" or state["error"] != "Native harness did not finish the localized SymPy task"
        or {p.stem for p in trust.glob(f"{name}-*.json")} != {f"{name}-initial"}
    ):
        raise ValueError("Expected the original localized audit stopped after the initial score")
    verify = software_witnesses(manifest)
    task, = create_benchmark(audit["benchmark"]).load()["test"]
    if manifest["input_membership"][name] != [task.task_id] or task.task_id in {
        item for rows in manifest["input_membership"]["source"].values() for item in rows
    }:
        raise ValueError("Localized native holdout membership changed")
    snapshots = _read(trust / "selection.json")["snapshots"]
    initial, selected = (snapshots[role]["id"] for role in ("initial", "selected"))
    actors = tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
    archive = trust / f"{name}-initial.json"
    row, = _read(archive)
    files, inputs, process, native = _invocation(run, f"{name}-initial", initial)
    _, expected_count, _ = verify(row, initial)
    old = [a for a in actors if a[0].startswith(files[0].parent.name + "-")]
    if not old:
        raise ValueError("Missing original official verdict input")
    final, = old[-1][2]["choices"]
    if (
        process["inference_calls"] != len(old) or native["stop_reason"] != "completed"
        or final["finish_reason"] != "stop" or final["message"].get("tool_calls")
        or final["message"]["content"] != native["answer"]
        or [entry[0] for entry in old] != [f"{files[0].parent.name}-{i:04d}" for i in range(1, len(old) + 1)]
        or row["status"] != "finished" or row["output"] != native["answer"]
        or row["messages"][0]["snapshot_id"] != inputs["snapshot_id"]
        or row["messages"][1:-expected_count] != native["messages"]
        or row["task"] != native_adapter.records.task_record(task)
    ):
        raise ValueError("The saved initial score differs from the native SymPy rollout")
    pending, _, process, native = _invocation(run, f"{name}-selected", selected)
    count = process["inference_calls"] - 1
    if len(actors) != manifest["budget"]["requests"] or "'message': 'BudgetExceeded'" not in native["stop_reason"]:
        raise ValueError("Localized selection did not reach its verified unbilled request")
    tail = SweMiniBudgetAudit(run, f"{name}-selected", pending, count)
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "swe-mini-budget", "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": [{
            "role": "initial", "repetition": 1, "snapshot_id": initial, "evidence": archive.name,
            "sha256": digest(archive), "reused": False,
            "witnesses": [{"file": str(path.relative_to(run)), "sha256": digest(path)} for path in files],
        }]}},
        "pending_witnesses": [{"file": str(path.relative_to(run)), "sha256": digest(path)} for path in pending],
    }, tail
