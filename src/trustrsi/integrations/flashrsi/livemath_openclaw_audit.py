"""Resume the missing LiveMathBench holdouts after native source selection."""

import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .openclaw_recovery import _last_tool_messages, _PROMPTS


_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _native_sample(run, invocation, task, snapshot, actors):
    directory = run / "invocations" / invocation
    paths = tuple(directory / filename for filename in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, paths)
    rows = [row for row in actors if row[0].startswith(invocation + "-")]
    if (
        inputs["snapshot_id"] != snapshot or inputs.get("editing")
        or inputs.get("original_prompt", inputs["prompt"]) != task.question
        or result["input_sha256"] != signature(inputs) or process["returncode"]
        or not rows or [row[0] for row in rows] != [f"{invocation}-{i:04d}" for i in range(1, len(rows) + 1)]
    ):
        raise ValueError("LiveMathBench sample does not match its frozen task or actor ledger")
    return paths, inputs, process, result["document"], rows


def _completed_initial(run, task, benchmark, role, episode_path, snapshot, actors, judges):
    from flashrsi.benchmarks.livemathbench._extract import math_postprocess_v2
    from flashrsi.benchmarks.livemathbench._label import extract_judge_label
    from flashrsi.benchmarks.livemathbench._prompts import JUDGE_PROMPT_CN, JUDGE_PROMPT_EN

    archive = run / "trust" / f"{role}.json"
    (row,) = _read(archive)
    episode = _read(episode_path)
    samples, verifier = row["messages"][:-1], row["messages"][-1]
    if (
        row["status"] != "finished" or row["task"] != native_adapter.records.task_record(task)
        or episode["status"] != "completed" or episode["verifier"] != verifier
        or episode["snapshot_id"] != snapshot or episode["task_id"] != task.task_id
        or episode["target_runs"] != ["finished"] * benchmark._n
        or verifier["labels"] != episode["labels"]
        or len(samples) != len(episode["judge_calls"]) or len(samples) != benchmark._n
    ):
        raise ValueError("Missing independently graded LiveMathBench initial samples")
    template = JUDGE_PROMPT_CN if task.metadata["language"] == "cn" else JUDGE_PROMPT_EN
    label_row = benchmark._rows_by_id[task.task_id]
    paths = [episode_path]
    for ordinal, (sample, judge) in enumerate(zip(samples, episode["judge_calls"], strict=True)):
        files, _, process, doc, calls = _native_sample(run, f"{role}-{ordinal + 1:06d}", task, snapshot, actors)
        request, response = judges[judge["id"]]
        prompt = template.format(question=label_row["question"], gold_answer=label_row["answer"],
                                 answer=math_postprocess_v2(doc["output"]))
        choice, = response["choices"]
        label = extract_judge_label(choice["message"]["content"])
        saved_config, *saved_messages = sample["messages"]
        sample_fields = ("status", "output", "usage", "error_message")
        if (
            process["wire_errors"] or process["inference_calls"] != len(calls) or doc["status"] != "finished"
            or saved_config["type"] != "RunConfig" or saved_config["snapshot_id"] != snapshot
            or saved_messages != doc["messages"] or any(sample[field] != doc[field] for field in sample_fields)
            or sample["sample_index"] != ordinal or sample["type"] != "LiveMathBenchSample"
            or request["messages"] != [{"role": "user", "content": prompt}]
            or judge["status"] != "graded" or judge["response_id"] != response["id"]
            or choice["finish_reason"] != "stop" or label not in ("yes", "no") or judge["label"] != label
            or sample["correct"] != int(label == "yes") or verifier["labels"][ordinal] != sample["correct"]
        ):
            raise ValueError("Saved LiveMathBench sample differs from its sealed actor or judge")
        paths.extend(files)
    return archive, paths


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
    files, inputs, process, doc, turns = _native_sample(run, pending, task, selected, actors)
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
