"""Resume the missing LiveMathBench holdouts after native source selection."""

import json
from pathlib import Path

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .livemath_receipts import native_live_math_sample, verified_live_math_episode
from .openclaw_recovery import _last_tool_messages, _PROMPTS


_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _completed_initial(run, task, benchmark, role, episode_path, snapshot, actors, judges):
    archive = run / "trust" / f"{role}.json"
    (row,) = _read(archive)
    return archive, verified_live_math_episode(run, task, benchmark, row, role, 1, episode_path, snapshot, actors, judges)


class LiveMathOpenClawAuditTail:
    """Close one unbilled OpenClaw sample from the observed tool results."""

    def __init__(self, role, invocation, inputs, files, doc, rows):
        self.role, self.invocation = role, invocation
        self.inputs, self.first = inputs, rows[0][1]
        _, last, response, *_ = rows[-1]
        self.request = {**last, "tool_choice": "none", "messages": [
            *last["messages"], *_last_tool_messages(doc, response, len(rows) - 1),
            {"role": "user", "content": _PROMPTS["livemathbench"]},
        ]}
        self.first_missing = f"{invocation}-{len(rows) + 1:04d}"
        self.proof = {"invocation_sha256": digest(files[0]), "first_missing_call": self.first_missing,
                      "old_calls": [{"call_id": row[0], "sha256": row[5]} for row in rows]}
        self.used = False

    def bind(self, output, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if output.name != self.invocation or {**payload, "config": config} != self.inputs:
            raise ValueError("LiveMathBench pending sample has a different task or snapshot")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.used or protocol != "chat" or request_id != self.invocation + "-0001" or actual != self.first:
                raise ValueError("LiveMathBench pending sample does not start at the sealed context")
            self.used = True
            write_json(output / "continued-livemath-budget.json", self.proof)
            return invoke(protocol, self.request, request_id=self.first_missing)

        return finish


def reconcile_livemath_openclaw_audit(run):
    run = Path(run).resolve()
    trust = run / "trust"
    manifest, state = (_read(run / name) for name in ("manifest.json", "status.json"))
    (audit,) = manifest["audits"]
    name = audit["name"]
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        != ("livemathbench", "evoprompt", "openclaw")
        or audit["benchmark"]["name"] != "livemathbench"
        or manifest["environments"] != [{"name": "livemathbench-native-runtime"}]
        or manifest["model"] != "deepseek-flash" or manifest["scope"] != "development_only"
        or manifest["formal_data_used"] or manifest["runs_formal_eval"] or manifest.get("resume_from")
        or state["status"] != "failed" or {path.stem for path in trust.glob(f"{name}-*.json")}
        != {f"{name}-initial", f"{name}-initial-rep2"}
    ):
        raise ValueError("Expected LiveMathBench native selection with two completed initial holdouts")
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    if manifest["input_membership"][name] != [task.task_id] or task.task_id in {
        task_id for rows in manifest["input_membership"]["source"].values() for task_id in rows
    }:
        raise ValueError("LiveMathBench holdout differs from the verified independent split")
    actors = tuple(settled(run, "chat", _CHAT))
    judges = {call: (request, response) for call, request, response, *_ in settled(run, "judge", _CHAT)}
    snapshots = _read(trust / "selection.json")["snapshots"]
    items = []
    initial = snapshots["initial"]["id"]
    for repetition, suffix in enumerate(("", "-rep2"), 1):
        role = f"{name}-initial{suffix}"
        episode = run / "environment-livemathbench" / f"{8 + repetition:06d}.json"
        archive, files = _completed_initial(run, task, benchmark, role, episode, initial, actors, judges)
        items.append({"role": "initial", "repetition": repetition, "snapshot_id": initial, "evidence": archive.name,
                      "sha256": digest(archive), "reused": False,
                      "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in files]})
    role = f"{name}-selected"
    pending = role + "-000001"
    selected = snapshots["selected"]["id"]
    files, inputs, process, doc, turns = native_live_math_sample(run, pending, task, selected, actors)
    count = len(turns)
    if (doc["status"] != "error" or count != 2 or process["inference_calls"] != count + 1
            or process["wire_errors"] != [{"error_type": "BudgetExceeded", "calls": count + 1}]
            or len(actors) != manifest["source_replay_budget"]["remaining_requests"]):
        raise ValueError("The selected audit sample did not stop at the unbilled request limit")
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "livemath-openclaw-budget", "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": items}},
        "pending_witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in files],
    }, LiveMathOpenClawAuditTail(role, pending, inputs, files, doc, turns)
