"""Recover a JobBench holdout from its original submission and rubric receipts."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .jobbench import judge_submission, unpack_submission

_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_jobbench_target(invocation, task, snapshot, ledger, *, snapshot_file=None):
    inputs, process, result = (_read(invocation / name) for name in ("input.json", "process.json", "result.json"))
    raw = result["document"]
    replies = [row for row in ledger if row[0].startswith(invocation.name + "-")]
    _require(
        replies and len(replies) == process["inference_calls"] and not process["returncode"]
        and not process["wire_errors"] and signature(inputs) == result["input_sha256"]
        and [row[0] for row in replies] == [f"{invocation.name}-{i:04d}" for i in range(1, len(replies) + 1)]
        and inputs["original_prompt"] == task.question and inputs["environment"]["task_id"] == task.task_id
        and inputs["snapshot_id"] == snapshot
        and raw["status"] == "finished",
        "JobBench target does not match its task, snapshot or settled requests",
    )
    final, = replies[-1][2]["choices"]
    _require(final["finish_reason"] == "stop" and final["message"]["content"] == raw["output"],
             "JobBench target answer differs from the official reply")
    if raw["messages"][0]["snapshot_id"] != snapshot:
        _require(snapshot_file is not None, "JobBench holdout snapshot identity changed")
        saved = native_adapter.snapshots.load_verified(snapshot_file, snapshot_id=snapshot)
        content = {name: sha256(file.content).hexdigest() for name, file in saved.files.items()}
        _require(content == raw["usage"]["trustrsi_materialized_files"],
                 "JobBench candidate checkout differs from its archived snapshot bytes")
    return raw, len(replies)


def _verification(source, task, snapshot, event, raw, row):
    verdict = Path(event["verifier_directory"]).resolve()
    archive = verdict.parent / "submission.tar"
    _require(
        verdict.is_relative_to(source / "environment-jobbench")
        and event["type"] == "HarborVerifier" and event["task_id"] == task.task_id
        and event["task_checksum"] == task.metadata["task_checksum"] and event["snapshot_id"] == snapshot
        and event["judge_model"] == "deepseek-flash" and digest(archive) == event["submission_sha256"]
        and _read(verdict / "verification.json")["status"] == "ok"
        and _read(verdict / "reward.json") == event["rewards"]
        and row["messages"][1:-1] == raw["messages"]
        and all(row[key] == raw[key] for key in ("status", "output", "error_message", "usage")),
        "JobBench saved holdout differs from its native target or verdict",
    )


def _replay_verifier(archive, image, episode, requests, replacement, limit):
    """Run the frozen verifier with official replies already in the ledgers."""
    visited = []

    def invoke(protocol, body, name):
        request, response = requests[name]
        actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
        _require(protocol == "chat" and request == actual and name not in visited,
                 "JobBench verifier replay changed a rubric request")
        visited.append(name)
        return replacement[1] if name == replacement[0] else response

    with TemporaryDirectory(prefix="trustrsi-jobbench-rubric-") as temporary:
        directory = Path(temporary)
        submission, logs = directory / "submission", directory / "logs"
        submission.mkdir()
        logs.mkdir()
        unpack_submission(archive.read_bytes(), submission)
        count = sum(f.is_file() and f.stat().st_size > 0 for f in submission.rglob("*"))
        _require(count > 0, "Recovered JobBench submission is empty")
        provider = SimpleNamespace(budget=SimpleNamespace(per_call_output=limit), invoke=invoke)
        rewards, calls = judge_submission(provider, episode, image, submission, logs, True)
    _require(calls == len(visited) == len(requests) and set(visited) == set(requests),
             "JobBench verifier did not consume the complete rubric ledger")
    return rewards, calls, count


def recover_jobbench_rubric(source, manifest, supplement, invocation, task, snapshot, target_calls):
    """Replay one submission's original verifier using its sealed rubric replies."""
    backup = Path(supplement["directory"]).resolve()
    recovery = backup / "judge-recovery.json"
    proof = _read(recovery)
    pending = _read(backup / "pending-rubric.json")
    status = _read(source / "status.json")
    _require(
        (manifest["source"]["name"], manifest["harness"]) == ("jobbench", "hermes")
        and status["status"] == "failed" and status["error"].startswith("Original JobBench judge failed; inspect ")
        and digest(recovery) == supplement["result_sha256"]
        and Path(pending["run"]).resolve() == source and proof["scope"] == "development_only"
        and proof["model"] == "deepseek-flash" and proof["request_limit"] == proof["model_calls"] == 1,
        "Expected a sealed JobBench holdout interrupted at an independent rubric",
    )
    verifier = Path(status["error"].removeprefix("Original JobBench judge failed; inspect ")).resolve()
    archive = verifier.parent.parent / "submission.tar"
    (environment,) = manifest["environments"]
    images = environment["built_images"][Path(task.env).name]
    _require(
        verifier.is_relative_to(source / "environment-jobbench") and _read(verifier)["status"] == "error"
        and digest(archive) == pending["source_submission_sha256"] == proof["source_submission_sha256"]
        and digest(invocation / "result.json") == pending["source_invocation_sha256"]
        and pending["judge_image"] == images["tests"],
        "Recovered JobBench verdict does not match the native submission",
    )
    call = pending["call_id"]
    episode = call.rsplit("-", 1)[0]
    rejection = verified_invalid_chat_reply(source / "provider-judge/deepseek-debug.sqlite3", call)
    repair, = settled(backup, "judge", _CHAT)
    _require(
        rejection and rejection[0] == "ValueError: Empty or truncated completion"
        and rejection[2]["finish_reason"] == "length" and call == proof["rescored_rubric"] == repair[0]
        and repair[1] == {**rejection[1], "max_tokens": 32768} and rejection[1]["max_tokens"] == 16384,
        "JobBench rubric retry changed more than its witnessed output limit",
    )
    replies = [row for row in settled(source, "judge", _CHAT, witnessed_rejection=call)
               if row[0].rsplit("-", 1)[0] == episode]
    _require(proof["reused_rubrics"] == [{"call_id": row[0], "archive_sha256": row[5]} for row in replies],
             "JobBench original rubric receipts changed")
    requests = {row[0]: (row[1], row[2]) for row in replies}
    requests[call] = (rejection[1], None)
    rewards, calls, files = _replay_verifier(archive, images["tests"], episode, requests, (call, repair[2]), 16384)
    _require(rewards == proof["outcome"], "JobBench offline verifier did not reproduce the recovered score")
    event = {
        "type": "HarborVerifier", "runner": "original JobBench test.sh / verify.py",
        "task_id": task.task_id, "task_checksum": task.metadata["task_checksum"], "snapshot_id": snapshot,
        "judge_model": "deepseek-flash", "judge": {"model_name": "deepseek-flash"}, "judge_calls": calls,
        "submitted_files": files, "submission_sha256": digest(archive), "rewards": rewards,
        "verifier_directory": str(backup / "verifier"), "images": images,
        "target_tool_events_preserved_in_native_messages": True,
    }
    discarded = {"provider": "provider-judge", "call_id": call, "state": "invalid_response"}
    witness = {
        "source_invocation": str(invocation), "recovered_score": rewards["reward"], "target_requests_reused": target_calls,
        "original_rubrics_reused": len(replies), "added_rubric_requests": 1, "model_calls_in_reconstruction": 0,
        "submission_sha256": digest(archive), "judge_recovery_sha256": digest(recovery),
    }
    witness["judge_recovery_directory"] = str(backup)
    return event, discarded, ledger_status(backup / "provider-judge"), witness


def recover_jobbench_audit(source, manifest, supplement):
    """Reattach observed scores to the sealed selection and return missing-arm inputs."""
    audit, = manifest["audits"]
    name = audit["name"]
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    snapshots = _read(source / "trust/selection.json")["snapshots"]
    target_ledger = tuple(settled(source, "chat", _CHAT))
    cached = {}
    previous = (("initial", 1), ("initial", 2), ("selected", 1))
    stems = {f"{name}-{role}" + ("-rep2" if repeat == 2 else ""): (role, repeat) for role, repeat in previous}
    _require({p.stem for p in (source / "trust").glob(f"{name}-*.json")} == stems.keys(),
             "Unexpected set of completed JobBench holdouts")
    for stem, (role, repeat) in stems.items():
        snapshot = snapshots[role]["id"]
        invocation = source / "invocations" / f"{stem}-000001"
        raw, _ = verify_jobbench_target(invocation, task, snapshot, target_ledger)
        row, = _read(source / "trust" / f"{stem}.json")
        _require(row["task"] == native_adapter.records.task_record(task), "JobBench holdout membership changed")
        _verification(source, task, snapshot, row["messages"][-1], raw, row)
        original = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
        scored, = benchmark.grade((original,))
        _require(scored.metrics == original.metrics, "JobBench saved native score changed")
        cached[name, role, repeat] = (scored,)

    snapshot = snapshots["selected"]["id"]
    invocation = source / "invocations" / f"{name}-selected-rep2-000001"
    raw, count = verify_jobbench_target(invocation, task, snapshot, target_ledger)
    event, discarded, ledger, witness = recover_jobbench_rubric(
        source, manifest, supplement, invocation, task, snapshot, count)
    record = {**{k: v for k, v in raw.items() if k != "task"}, "messages": [*raw["messages"], event]}
    cached[name, "selected", 2] = benchmark.grade((native_adapter.records.decode(record, task=task),))
    return cached, discarded, ledger, witness


def verify_empty_jobbench_arm(source, manifest, audit, arm, executions):
    """Keep an original empty verdict while allowing a development submission probe."""
    _require(
        _read(source / "status.json")["status"] == "completed" and manifest["source"]["name"] == "jobbench"
        and audit["benchmark"]["name"] == "jobbench"
        and set(arm) == {"audit", "role", "repetition", "sha256"},
        "JobBench submission probe requires a complete native development audit",
    )
    original, = (entry for entry in executions if (entry.role, entry.repetition) == (arm["role"], arm["repetition"]))
    witness = source / "trust" / original.evidence
    _require(digest(witness) == arm["sha256"], "Original JobBench submission probe evidence changed")
    row, = original.rows
    event = row.messages[-1]
    _require(
        row.status == "finished" and row.metrics["reward"] == 0
        and event["type"] == "HarborVerifier" and event["submitted_files"] == event["judge_calls"] == 0
        and event["rewards"]["reward"] == 0,
        "Only a witnessed empty submission is eligible for a separate development probe",
    )
    return {
        "scope": "development_submission_probe", "original_evidence": str(witness),
        "original_sha256": arm["sha256"], "original_reward": 0, "original_submitted_files": 0,
        "role": original.role, "repetition": original.repetition, "snapshot_id": original.snapshot_id,
    }
