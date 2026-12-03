"""Reconcile an unchanged rubric request retried by the original JobBench judge."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .jobbench_audit import _CHAT, _read, _replay_verifier, _require, verify_jobbench_target


def _verified_rubrics(run, episode, timeout, successor):
    database = run / "provider-judge/deepseek-debug.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        identity = json.loads(db.execute("select value from settings").fetchone()[0])
        calls = db.execute(
            "select call_id,status,request_hash,request,response,input_reported,output_reported,error "
            "from calls where call_id like ? order by call_id", (episode + "-%",),
        ).fetchall()
    _require(identity["endpoint"] == _CHAT and identity["model"] == "deepseek-flash",
             "Expected the original official JobBench judge")
    originals = [row for row in calls if row[0] == timeout]
    _require(len(originals) == 1, "Expected one original JobBench timeout")
    old = originals[0]
    _require(old[1] == "transport_unknown" and old[4] is None and old[-1] == "TimeoutError"
             and [row[:2] for row in calls if row[2] == old[2]] ==
             [(timeout, "transport_unknown"), (successor, "success")],
             "JobBench timeout has no unique successful native retry")

    requests, anchors = {}, {}
    for ordinal, (name, state, checksum, body, reply, inp, out, _) in enumerate(calls, 1):
        _require(name == f"{episode}-{ordinal:04d}"
                 and sha256((_CHAT + "\0" + body).encode()).hexdigest() == checksum,
                 "JobBench native rubric order or request digest changed")
        if name == timeout:
            continue
        _require(state == "success" and min(inp, out) >= 0, "Unsettled JobBench rubric response")
        request, response = json.loads(body), json.loads(reply)
        _require(request["model"] == response["model"] == "deepseek-flash"
                 and (name != successor or body == old[3]), "JobBench judge request binding changed")
        canonical = f"{episode}-{len(requests) + 1:04d}"
        requests[canonical] = request, response
        anchors[canonical] = {"provider_call": name, "request_sha256": checksum}
    _require(anchors.get(timeout) == {"provider_call": successor, "request_sha256": old[2]},
             "The observed successful retry does not cover the same rubric")
    return requests, anchors


def recover_jobbench_native_retry(run, manifest, ref):
    """Reuse one target and its complete rubric set, with the old timeout retained."""
    path = Path(ref["path"]).resolve()
    proof = _read(path)
    status = _read(run / "status.json")
    prefix = "Original JobBench judge failed; inspect "
    _require(
        digest(path) == ref["sha256"] and set(ref) == {"path", "sha256"}
        and (manifest["algorithm"]["name"], manifest["harness"], manifest["source"]["name"]) ==
        ("evoprompt", "hermes", "jobbench")
        and manifest["scope"] == proof["scope"] == "development_only" and not manifest["formal_data_used"]
        and manifest["model"] == proof["model"] == "deepseek-flash" and not manifest["runs_formal_eval"]
        and not proof["formal"] and proof["model_calls"] == 0
        and digest(run / "manifest.json") == proof["source_manifest"]["sha256"]
        and status["status"] == "failed" and status["error"].startswith(prefix)
        and not (run / "result.json").exists(),
        "Expected a frozen JobBench developer result with an independently replayed retry",
    )
    audit, = manifest["audits"]
    name = audit["name"]
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    selection_path = run / "trust/selection.json"
    snapshot = _read(selection_path)["snapshots"]["initial"]["id"]
    invocation = run / "invocations" / f"{name}-initial-000001"
    verifier = Path(status["error"].removeprefix(prefix)).resolve()
    archive = verifier.parent.parent / "submission.tar"
    _require(
        verifier.is_relative_to(run / "environment-jobbench") and _read(verifier)["status"] == "ok"
        and digest(verifier) == proof["original_verification"]["sha256"]
        and digest(archive) == proof["submission"]["sha256"]
        and digest(selection_path) == proof["selection"]["sha256"]
        and digest(invocation / "result.json") == proof["target_result"]["sha256"]
        and task.task_id == proof["task_id"] and manifest["input_membership"][name] == [task.task_id]
        and not any(task.task_id in ids for ids in manifest["input_membership"]["source"].values())
        and not any((run / "trust").glob(f"{name}-*.json")),
        "JobBench retry proof does not belong to this sealed submission and holdout",
    )
    raw, target_calls = verify_jobbench_target(
        invocation, task, snapshot, tuple(settled(run, "chat", _CHAT)), snapshot_file=run / "trust/initial.json",
    )
    _require(target_calls == proof["target_requests"], "JobBench target ledger changed")
    timeout, successor = proof["discarded_transport_unknown"], proof["successful_native_retry"]
    _require((timeout, successor) == ("jobbench-3-0014", "jobbench-3-0015"),
             "Unexpected frozen JobBench timeout and retry")
    episode = timeout.rsplit("-", 1)[0]
    requests, anchors = _verified_rubrics(run, episode, timeout, successor)
    _require(anchors == proof["rubric_replay"], "Archived independent rubrics changed")
    environment, = manifest["environments"]
    images = environment["built_images"][Path(task.env).name]
    outcome, calls, files = _replay_verifier(
        archive, images["tests"], episode, requests, (None, None), manifest["budget"]["per_call_output"],
    )
    _require(
        outcome == proof["score"] == _read(verifier.parent / "reward.json")
        and outcome["reward"] == _read(verifier)["reward"]
        and calls == proof["verified_judge_requests"] and files == proof["submitted_files"],
        "JobBench replay changed the original rubric-based grade",
    )
    event = {
        "type": "HarborVerifier", "runner": "original JobBench test.sh / verify.py",
        "task_id": task.task_id, "task_checksum": task.metadata["task_checksum"], "snapshot_id": snapshot,
        "judge_model": "deepseek-flash", "judge": {"model_name": "deepseek-flash"}, "judge_calls": calls,
        "submitted_files": files, "submission_sha256": digest(archive), "rewards": outcome,
        "verifier_directory": str(verifier.parent), "images": images,
        "target_tool_events_preserved_in_native_messages": True,
    }
    record = {**{k: v for k, v in raw.items() if k != "task"}, "messages": [*raw["messages"], event]}
    rows = benchmark.grade((native_adapter.records.decode(record, task=task),))
    return (
        {(name, "initial", 1): rows},
        {"provider": "provider-judge", "call_id": timeout, "state": "transport_unknown"},
        {"recovered_score": outcome["reward"], "target_requests_reused": target_calls,
         "rubric_requests_reused": calls, "model_calls_in_reconstruction": 0,
         "identical_judge_retry": anchors[timeout], "original_timeout_billing": "unknown"},
    )
