"""Regrade sealed WideSearch holdouts and isolate an ungraded truncated arm."""

from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .runtime.role_relay import role_relay


_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _no_provider(*args, **kwargs):
    raise AssertionError("The sealed WideSearch audit can only use its archived judge replies")


def _verify_reply_stop(run, stem, selected, native_task):
    folder = run / "invocations" / (stem + "-000001")
    inputs, process, result = (_read(folder / n) for n in ("input.json", "process.json", "result.json"))
    count = process["inference_calls"]
    call = f"{folder.name}-{count:04d}"
    db = run / "provider-chat/deepseek-debug.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        found = connection.execute("SELECT call_id, status, error, response FROM calls WHERE status!='success'").fetchall()
    if len(found) != 1:
        raise ValueError("Expected one terminal WideSearch provider rejection")
    identifier, state, error, raw = found[0]
    choice, = json.loads(raw)["choices"]
    if (identifier != call or state != "invalid_response" or error != "ValueError: Empty or truncated completion"
            or choice["finish_reason"] != "length" or choice["message"].get("tool_calls")
            or inputs["snapshot_id"] != selected or inputs["original_prompt"] != native_task.question
            or signature(inputs) != result["input_sha256"] or process["returncode"]
            or result["document"]["status"] != "error"
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": count}]):
        raise ValueError("WideSearch did not stop at the witnessed incomplete arm")
    groups = defaultdict(list)
    for name, *_ in settled(run, "chat", _CHAT, witnessed_rejection=call):
        groups[name.rsplit("-", 1)[0]].append(name)
    if groups[folder.name] != [f"{folder.name}-{i:04d}" for i in range(1, count)]:
        raise ValueError("The interrupted WideSearch request sequence changed")
    return groups, {"provider": "provider-chat", "call_id": call, "state": state}


def _verify_frozen_deadline(run, stem, initial, native_task):
    folder = run / "invocations" / (stem + "-000001")
    original = folder / "input.json"
    inputs = _read(original)
    if (list(folder.iterdir()) != [original] or inputs["snapshot_id"] != initial
            or inputs["original_prompt"] != native_task.question
            or _read(run / "status.json").get("error") != "Container runtime deadline exceeded"):
        raise ValueError("Expected the aborted WideSearch frozen arm without a native result")
    groups = defaultdict(list)
    replies = []
    for ident, _, response, *_ in settled(run, "chat", _CHAT):
        role, _ = ident.rsplit("-", 1)
        groups[role].append(ident)
        if role == folder.name:
            replies.append(response["choices"][0])
    if (not replies or groups[folder.name] != [f"{folder.name}-{i:04d}" for i in range(1, len(replies) + 1)]
            or any(r["finish_reason"] != "tool_calls" for r in replies[:-1])
            or replies[-1]["finish_reason"] != "stop" or replies[-1]["message"]["content"].strip() != "<"
            or replies[-1]["message"].get("tool_calls")):
        raise ValueError("Expected the settled, incomplete final reply from the interrupted frozen arm")
    return groups


def reconcile_widesearch_audit(run):
    """Reproduce complete arms using their independent official judge replies."""
    from flashrsi.benchmarks.widesearch import REVISION, _scores
    from flashrsi.integrations._widesearch_grade import evaluate

    run = Path(run).resolve()
    manifest = _read(run / "manifest.json")
    audit, = manifest["audits"]
    trust = run / "trust"
    env, = manifest["environments"]
    pair = (manifest["algorithm"]["name"], manifest["harness"])
    if (manifest["source"]["name"] != "widesearch" or audit["benchmark"]["name"] != "widesearch"
            or pair not in {("evoprompt", "pi"), ("opro", "hermes")}
            or manifest["model"] != "deepseek-flash" or manifest["runs_formal_eval"] is not False
            or manifest.get("resume_from") or _read(run / "status.json")["status"] != "failed"
            or env["name"] != "web-research-native"):
        raise ValueError("Expected an interrupted native WideSearch development audit")
    name = audit["name"]
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    member = manifest["input_membership"]
    if member[name] != [task.task_id] or task.task_id in {i for ids in member["source"].values() for i in ids}:
        raise ValueError("WideSearch holdout membership changed")
    gold = benchmark._rows_by_id[task.task_id]["_gold_sha256"]
    if env["gold_checksums"][task.task_id] != gold:
        raise ValueError("Frozen WideSearch reference changed")
    snapshots = _read(trust / "selection.json")["snapshots"]
    roles = [("initial", 1), ("initial", 2)]
    rejection = {}
    if pair == ("opro", "hermes"):
        calls = _verify_frozen_deadline(run, name + "-frozen", snapshots["initial"]["id"], task)
        roles.extend((("selected", 1), ("selected", 2)))
    else:
        calls, discarded = _verify_reply_stop(run, name + "-selected", snapshots["selected"]["id"], task)
        rejection = {"discarded": discarded}
    judges = defaultdict(dict)
    for call, question, reply, _, _, checksum in settled(run, "judge", _CHAT):
        family, _, _ = call.rpartition("-judge-")
        judges[family][call] = (question, reply, checksum)
    completed = [f"{name}-{role}" + (f"-rep{rep}" if rep > 1 else "") for role, rep in roles]
    if {f.stem for f in trust.glob(name + "-*.json")} != set(completed):
        raise ValueError("WideSearch audit files changed before reconciliation")
    entries = []
    source_episodes = sum(key.startswith("source-") for key in calls)
    for index, ((role, rep), stem) in enumerate(zip(roles, completed, strict=True), 1):
        folder = run / "invocations" / (stem + "-000001")
        paths = [folder / n for n in ("input.json", "process.json", "result.json")]
        inputs, process, native = map(_read, paths)
        doc = native["document"]
        archive = trust / (stem + ".json")
        row, = _read(archive)
        snapshot = snapshots[role]["id"]
        retrieval, verdict = row["messages"][-2:]
        target_calls = calls[folder.name]
        if (row["task"] != native_adapter.records.task_record(task)
                or inputs["original_prompt"] != task.question or inputs["snapshot_id"] != snapshot
                or native["input_sha256"] != signature(inputs) or process["returncode"] or process["wire_errors"]
                or target_calls != [f"{folder.name}-{i:04d}" for i in range(1, process["inference_calls"] + 1)]
                or not target_calls or row["messages"][0]["snapshot_id"] != snapshot
                or row["messages"][1:-2] != doc["messages"] or row["output"] != doc["output"]
                or row["status"] != doc["status"] or row["status"] != "finished"
                or retrieval["type"] != "PublicWebRetrieval" or retrieval["task_id"] != task.task_id
                or not any(op["result"].get("matches") for op in retrieval["operations"])):
            raise ValueError("WideSearch archived arm differs from its task or source replies")
        episode = f"widesearch-{source_episodes + index}"
        recorded = judges[episode]
        replies = {k: pair[:2] for k, pair in recorded.items()}
        provider = SimpleNamespace(budget=SimpleNamespace(per_call_output=manifest["budget"]["per_call_output"]),
                                   invoke=_no_provider)
        with role_relay({"judge": text_worker_transport(provider, replies, frozenset(replies))}, episode) as (roles, used, errors):
            llm = {k: roles["judge"][k] for k in ("model_name", "api_key", "base_url")}
            scores, usage = evaluate(benchmark._queries_by_id[task.task_id], row["output"],
                                     {"llm": llm, "timeout": 120, "max_retries": 0})
        if (replies or errors or verdict != {
            "type": "WideSearchVerifier", "judge_revision": REVISION, "scores": _scores(scores),
            "judge_calls": used["judge"], "judge_model": "deepseek-flash", "task_id": task.task_id,
            "task_checksum": task.metadata["task_checksum"], "snapshot_id": snapshot,
        } or row["usage"]["benchmark_judge"] != usage or row["metrics"] != verdict["scores"]):
            raise ValueError("WideSearch independent archived grade did not reproduce")
        entries.append({"role": role, "repetition": rep, "snapshot_id": snapshot,
                        "evidence": archive.name, "sha256": digest(archive), "reused": False,
                        "witnesses": [{"file": str(f.relative_to(run)), "sha256": digest(f)} for f in paths]})
    return {"schema": "trustrsi.reconciled-executions.v1", "reconciler": "widesearch-output-stop",
            "source": str(run), "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
            "audits": {name: {"task_ids": [task.task_id], "executions": entries}}, **rejection}
