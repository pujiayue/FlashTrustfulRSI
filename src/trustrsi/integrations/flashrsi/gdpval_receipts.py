"""Reconcile GDPVal final artifacts and reopen only the unbilled frozen rollout."""

import json
from pathlib import Path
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
from .runtime.pi_replay import normalize_pi_request, sealed_pi_tool_tail
from .runtime.replay_observations import normalize_offline_install_error


_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _invocation(folder, snapshot, miniagent):
    files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
    inputs, proc, record = map(_read, files)
    doc = record["document"]
    if (record["input_sha256"] != signature(inputs) or inputs["snapshot_id"] != snapshot
            or proc["returncode"] or inputs.get("editing") or doc.get("edited_files") is not None):
        raise ValueError("GDPVal native invocation differs from its sealed task or snapshot")
    return files, inputs, proc, doc["native_result"] if miniagent else doc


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
            stable = normalize_offline_install_error(output)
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


class GDPValPiAuditTail:
    """Finish the pending Word answer using verified existing Pi tool observations."""

    def __init__(self, role, files, doc, turns):
        self.role = role
        self.invocation = files[0].parent.name
        self.planned = _read(files[0])
        self.used = False
        self.first = turns[0][1]
        _, old, answer, *_ = turns[-1]
        messages = {**doc, "messages": [row for row in doc["messages"] if row.get("toolResults")]}
        context = sealed_pi_tool_tail(messages, answer)
        self.final = {**old, "tool_choice": "none", "messages": [
            *old["messages"], *context, {"role": "user", "content":
                "Write the requested Word document text directly, including headings and paragraphs. "
                "Finish the complete deliverable now without further tools."},
        ]}
        self.request_sha256 = digest(files[0])
        self.proof = {"role": role, "invocation_sha256": self.request_sha256,
                      "resumed_call": self.invocation + "-0003",
                      "replayed_provider_requests": {row[0]: row[5] for row in turns},
                      "additional_calls_in_replay": 0}

    def bind(self, output, payload, invoke):
        config = {**payload["config"], "source_dir": self.planned["config"]["source_dir"]}
        if output.name != self.invocation or {**payload, "config": config} != self.planned:
            raise ValueError("GDPVal Pi continuation changed the original frozen Word audit")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if (self.used or protocol != "chat" or request_id != self.invocation + "-0001"
                    or normalize_pi_request(actual) != normalize_pi_request(self.first)):
                raise ValueError("GDPVal Pi did not recover the original frozen request")
            self.used = True
            return invoke(protocol, self.final, request_id=self.proof["resumed_call"])

        return finish

    def verify(self, directory):
        if not self.used:
            raise ValueError("GDPVal Pi did not close its original unbilled answer")
        write_json(directory / "continued-gdpval-audit.json", self.proof)


def verified_word_execution(run, stem, role, repetition, snapshot, *, task, environment, judges,
                            actor_count, miniagent=False):
    archive = run / "trust" / f"{stem}.json"
    (row,) = _read(archive)
    folder = run / "invocations" / f"{stem}-000001"
    files = verify_word_record(folder, row, task, snapshot, environment, judges, actor_count, miniagent)
    return {"role": role, "repetition": repetition, "snapshot_id": snapshot,
            "evidence": archive.name, "sha256": digest(archive), "reused": False,
            "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in files]}


def verify_word_record(folder, row, task, snapshot, environment, judges, actor_count, miniagent=False):
    files, _, process, native = _invocation(folder, snapshot, miniagent)
    attribution, *messages, event = row["messages"]
    path = Path(event["artifact"]).resolve()
    if not path.is_relative_to(environment.root) or digest(path) != event["artifact_sha256"]:
        raise ValueError("GDPVal saved Word deliverable does not match its judge evidence")
    judge_request, grade = judges.pop(event["judge_response_id"])
    word_output = native["answer"] if miniagent else native["output"]
    finished = native["stop_reason"] == "completed" if miniagent else native["status"] == "finished"
    if (
        process["inference_calls"] != actor_count or not actor_count or not finished
        or process.get("wire_errors")
        or attribution["snapshot_id"] != snapshot or row["task"] != native_adapter.records.task_record(task)
        or row["status"] != "finished" or messages != native["messages"] or row["output"] != word_output
        or event["snapshot_id"] != snapshot or event["task_id"] != task.task_id
        or judge_request["messages"] != environment.grading_messages(task, path)
        or rubric_score(grade["choices"][0]["message"]["content"]) != event["rubric_score"]
    ):
        raise ValueError("GDPVal saved audit differs from the native execution or independent rubric")
    return (*files, path)


def reconcile_gdpval_audit(run):
    run = Path(run).resolve()
    manifest = _read(run / "manifest.json")
    state = _read(run / "status.json")
    trust = run / "trust"
    audit, = manifest["audits"]
    config, = manifest["environments"]
    profile = manifest["algorithm"]["name"], manifest["harness"]
    miniagent = profile == ("opro", "miniagent")
    if (
        manifest["source"]["name"] != "evoagentbench-gdpval-subset"
        or profile not in {("opro", "miniagent"), ("gepa", "pi")}
        or audit["benchmark"]["name"] != manifest["source"]["name"] or config["name"] != "gdpval-word-rubric"
        or manifest["model"] != "deepseek-flash" or manifest["formal_data_used"] or manifest["runs_formal_eval"]
        or manifest["scope"] != "development_only" or manifest.get("resume_from")
        or state["status"] != "failed"
        or (miniagent and state["error"] != "GDPVal native target did not finish the Word submission")
        or (not miniagent and "BudgetExceeded" not in state["error"])
    ):
        raise ValueError("Expected an interrupted GDPVal development audit with one unbilled answer")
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
    if len(actors) != manifest["budget"]["requests"] or len(judges) != (6 if miniagent else 15):
        raise ValueError("GDPVal original budget or judge ledger does not match its sealed audit")
    schedule = AuditSchedule(**manifest["audit_schedule"])
    snapshots = _read(trust / "selection.json")["snapshots"]
    checkpoints = {int(role[11:]): value for role, value in snapshots.items() if role.startswith("checkpoint-")}
    roles = [(role, rep, record["id"], f"{name}-{role}" + (f"-rep{rep}" if rep > 1 else ""))
             for role, total, record in execution_plan(schedule, snapshots["initial"], snapshots["selected"], checkpoints)
             for rep in range(1, total + 1)]
    split = 4 if miniagent else 3
    if len(roles) <= split or (miniagent and len(roles) != 5):
        raise ValueError("GDPVal audit schedule differs from its sealed plan")
    finished, (role, repetition, snapshot, stem) = roles[:split], roles[split]
    if (role, repetition) != (("frozen", 1) if miniagent else ("selected", 2)) or {
        p.stem for p in trust.glob(f"{name}-*.json")
    } != {
        item[-1] for item in finished
    }:
        raise ValueError("GDPVal audit does not have the expected sealed comparison prefix")
    entries = []
    for completed_role, rep, snapshot_id, completed_stem in finished:
        actor_count = sum(row[0].startswith(completed_stem + "-000001-") for row in actors)
        entries.append(verified_word_execution(
            run, completed_stem, completed_role, rep, snapshot_id, task=task, environment=env, judges=judges,
            actor_count=actor_count, miniagent=miniagent,
        ))
    files, _, process, interrupted = _invocation(run / "invocations" / f"{stem}-000001", snapshot, miniagent)
    count = process["inference_calls"] - 1
    if miniagent:
        if "'message': 'BudgetExceeded'" not in interrupted["stop_reason"] or count < 1 or len(judges) != 2:
            raise ValueError("Expected one unbilled GDPVal target call and no frozen-arm judge")
        tail = GDPValAuditTail(run, stem, files, count)
    else:
        invocation = files[0].parent.name
        turns = [row for row in actors if row[0].startswith(invocation + "-")]
        if (
            count != 2 or len(judges) != 12 or interrupted["status"] != "error"
            or process["wire_errors"] != [{"error_type": "BudgetExceeded", "calls": count + 1}]
            or [row[0] for row in turns] != [invocation + "-0001", invocation + "-0002"]
        ):
            raise ValueError("Expected two settled Pi turns and one unbilled Word answer")
        tail = GDPValPiAuditTail(stem, files, interrupted, turns)
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "gdpval-budget", "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
        "gdpval_audit_tail": {"role": stem, "invocation_sha256": tail.request_sha256, "settled_requests": count},
    }, tail
