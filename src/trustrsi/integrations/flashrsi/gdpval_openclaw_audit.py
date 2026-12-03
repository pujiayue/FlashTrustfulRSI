"""Finish the interrupted GDPVal Word audit from its settled OpenClaw context."""

from pathlib import Path
from types import SimpleNamespace

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.protocols.holdout import audit_tasks
from trustrsi.provider import write_json

from .gdpval import GDPValWordEnvironment
from .gdpval_receipts import _CHAT, _invocation, _read, verified_word_execution, verify_word_record
from .openclaw_recovery import _last_tool_messages

_ROLE = "heldout-selected-rep2"
_INVOCATION = _ROLE + "-000001"
_TURN_LIMIT = 64
_FINAL_INSTRUCTION = (
    "Write the requested Word deliverable text now, with its required headings and paragraphs. "
    "Use the work already recorded. Return the complete text as your final answer without more tools."
)


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


class GDPValOpenClawAuditTail:
    role, invocation = _ROLE, _INVOCATION

    def __init__(self, inputs, doc, actors):
        self.inputs = inputs
        self.first = actors[0][1]
        count = len(actors)
        _, last, answer, *_ = actors[-1]
        self.request = {**last, "tool_choice": "none", "messages": [
            *last["messages"], *_last_tool_messages(doc, answer, count - 1),
            {"role": "user", "content": _FINAL_INSTRUCTION},
        ]}
        self.first_missing = f"{self.invocation}-{count + 1:04d}"
        self.proof = {
            "first_missing_call": self.first_missing,
            "prior_calls": [{"call_id": row[0], "sha256": row[5]} for row in actors],
        }
        self.used = False

    def bind(self, directory, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        _require(directory.name == self.invocation and {**payload, "config": config} == self.inputs,
                 "GDPVal OpenClaw audit changed its original prompt or selected snapshot")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            _require(not self.used and protocol == "chat" and request_id == f"{self.invocation}-0001"
                     and actual == self.first, "The GDPVal audit did not reach its sealed first request")
            self.used = True
            write_json(directory / "continued-gdpval-openclaw.json", self.proof)
            return invoke(protocol, self.request, request_id=self.first_missing)

        return finish

    def verify(self, directory):
        _require(self.used, "GDPVal audit did not consume the original OpenClaw history")
        write_json(directory / "continued-gdpval-audit.json", self.proof)


def reconcile_gdpval_openclaw_audit(run, budget):
    run = Path(run).resolve()
    plan = run / "manifest.json"
    manifest, status = _read(plan), _read(run / "status.json")
    trust = run / "trust"
    (audit,) = manifest["audits"]
    (config,) = manifest["environments"]
    benchmark_name = "evoagentbench-gdpval-subset"
    _require(
        manifest["source"]["name"] == audit["benchmark"]["name"] == benchmark_name
        and (manifest["algorithm"]["name"], manifest["harness"]) == ("skillopt", "openclaw")
        and manifest["scope"] == "development_only" and manifest["model"] == "deepseek-flash"
        and manifest["formal_data_used"] is False and manifest["runs_formal_eval"] is False
        and not any(manifest.get(key) for key in ("resume_from", "invocation_prefix", "first_source_call"))
        and status == {"status": "failed", "error_type": "RuntimeError",
                       "error": f"Native trajectory failed: OpenClaw reached max_iterations={_TURN_LIMIT}"}
        and audit["name"] == "heldout" and config["name"] == "gdpval-word-rubric"
        and manifest["target"]["max_turns"] == _TURN_LIMIT and budget == manifest["budget"]
        and manifest["audit_schedule"] == {"repeats": 2, "frozen_repeats": 1, "checkpoint_indices": [1]},
        "Expected the original SkillOpt OpenClaw Word audit with its frozen recipe and budget",
    )
    source = create_benchmark(manifest["source"])
    pool = source.load()
    source_tasks = {task.task_id: task for split in ("train", "dev") for task in pool[split]}
    bench = create_benchmark(audit["benchmark"])
    task, = audit_tasks(bench, source_tasks.values())
    _require(manifest["input_membership"]["heldout"] == [task.task_id], "GDPVal independent holdout changed")
    environment = GDPValWordEnvironment(SimpleNamespace(directory=run, config=config, native_benchmarks=(source, bench)))
    environment.prepare((*source_tasks.values(), task))
    selection = _read(trust / "selection.json")
    snapshots = selection["snapshots"]
    (decision,) = (e["decision"] for e in _read(trust / "events.json") if e["kind"] == "decision")
    _require(set(snapshots) == {"initial", "selected"} and snapshots["initial"] == snapshots["selected"]
             and selection["native_policy_unchanged"] is True and decision["parent_id"] == snapshots["initial"]["id"]
             and decision["kind"] == "fast" and decision["accepted"] is False,
             "Expected the original SkillOpt decision to retain its initial snapshot")
    candidate = decision["candidate_id"]
    _require(candidate != decision["parent_id"], "Expected a distinct archived GDPVal candidate")
    candidate_file = trust / "native/snapshots" / f"{candidate}.json"
    native_adapter.snapshots.load_verified(candidate_file, snapshot_id=candidate)
    actors = tuple(settled(run, "chat", _CHAT))
    judges = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _CHAT)}
    arms = (("initial", 1), ("initial", 2), ("selected", 1))
    entries = []
    for role, repeat in arms:
        stem = f"heldout-{role}" + ("-rep2" if repeat == 2 else "")
        entries.append(verified_word_execution(
            run, stem, role, repeat, snapshots[role]["id"], task=task, environment=environment, judges=judges,
            actor_count=sum(row[0].startswith(f"{stem}-000001-") for row in actors),
        ))
    _require({path.name for path in trust.glob("heldout-*.json")} == {item["evidence"] for item in entries},
             "The Word audit must have exactly three completed arms")
    witnesses = [{"file": str(candidate_file.relative_to(run)), "sha256": digest(candidate_file)}]
    for number, (name, snapshot) in enumerate((
        ("00001-baseline", decision["parent_id"]), ("00002-train", decision["parent_id"]),
        ("00004-candidate_dev", candidate),
    ), 1):
        trace = trust / "native/trajectories" / f"{name}.json"
        record = _read(trace)
        row, = record["trajectories"]
        _require(record["snapshot_id"] == snapshot, "Native GDPVal evolution snapshot changed")
        source_task = source_tasks[row["task"]["task_id"]]
        folder = run / "invocations" / f"source-{number:06d}"
        files = verify_word_record(folder, row, source_task, snapshot, environment, judges,
                                   sum(item[0].startswith(folder.name + "-") for item in actors))
        trajectory = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=source_task)
        grade, = source.grade((trajectory,))
        _require(grade.metrics == row["metrics"], "The archived GDPVal source grade changed")
        witnesses.extend({"file": str(path.relative_to(run)), "sha256": digest(path)} for path in (*files, trace))
    _require(not judges, "Unmatched original GDPVal rubric replies")
    files, inputs, process, doc = _invocation(run / "invocations" / _INVOCATION, snapshots["selected"]["id"], False)
    turns = [row for row in actors if row[0].startswith(_INVOCATION + "-")]
    _require(
        inputs["original_prompt"] == environment.submission_prompt(task)
        and doc["status"] == "error" and doc["output"] == ""
        and doc["error_message"] == f"OpenClaw reached max_iterations={_TURN_LIMIT}"
        and process["inference_calls"] == _TURN_LIMIT and not process["wire_errors"]
        and doc["messages"][-1] == {"type": "agent_end", "status": "error", "stop_reason": "max_iterations",
                                    "iterations": _TURN_LIMIT}
        and [row[0] for row in turns] == [f"{_INVOCATION}-{i:04d}" for i in range(1, _TURN_LIMIT + 1)]
        and all(row[2]["choices"][0]["finish_reason"] == "tool_calls" for row in turns),
        "Expected the exact original OpenClaw limit, Word prompt and settled tool replies",
    )
    tail = GDPValOpenClawAuditTail(inputs, doc, turns)
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "gdpval-openclaw-turn-limit",
        "source": str(run), "manifest_sha256": digest(plan), "model_calls": 0,
        "audits": {"heldout": {"task_ids": [task.task_id], "executions": entries}},
        "source_witnesses": witnesses, "interrupt_sha256": digest(files[2]), "openclaw_tail": tail.proof,
    }, tail
