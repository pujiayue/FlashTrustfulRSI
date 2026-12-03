"""Continue the independently scored public sports research audit after HTTP 429."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.protocols.holdout import audit_tasks

from .deepsearch_audit import PublicChatAuditTail, _checked_public_observations
from .web_research_receipts import replay_judge, verify_web_episode

_CHAT = "https://api.deepseek.com/chat/completions"
_ROLE = "heldout-selected-rep2"
_INVOCATION = _ROLE + "-000001"
_INTERRUPTED = _INVOCATION + "-0004"


def _read(file):
    return json.loads(file.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def reconcile_widesearch_rate_limit(source, budget):
    run = Path(source).resolve()
    m = _read(run / "manifest.json")
    trust = run / "trust"
    audit, = m["audits"]
    config, = m["environments"]
    state = _read(run / "status.json")
    _require(
        (m["source"]["name"], m["algorithm"]["name"], m["harness"]) == ("widesearch", "ahe", "openclaw")
        and m["scope"] == "development_only" and m["model"] == "deepseek-flash"
        and m["formal_data_used"] is False and m["runs_formal_eval"] is False
        and not any(m.get(key) for key in ("resume_from", "invocation_prefix", "first_source_call"))
        and audit["name"] == "heldout" and audit["benchmark"]["name"] == "widesearch"
        and config["name"] == "web-research-native" and budget == m["budget"]
        and m["audit_schedule"] == {"repeats": 2, "frozen_repeats": 1, "checkpoint_indices": [1]}
        and state["status"] == "failed",
        "Expected a sealed native AHE development run for the WideSearch rate-limit continuation",
    )
    source_tasks = create_benchmark(m["source"]).load()
    benchmark = create_benchmark(audit["benchmark"])
    task, = audit_tasks(benchmark, (*source_tasks["train"], *source_tasks["dev"]))
    _require(m["input_membership"]["heldout"] == [task.task_id] == ["ws_en_016"]
             and config["gold_checksums"][task.task_id] == benchmark._rows_by_id[task.task_id]["_gold_sha256"],
             "WideSearch public sports task or frozen reference changed")
    database = run / "provider-chat/deepseek-debug.sqlite3"
    receipt = {"call_id": _INTERRUPTED, **verified_http_interruption(database, _INTERRUPTED, _CHAT)}
    _require(receipt["http_status"] == 429, "Expected the original official HTTP 429 response")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        raw, = db.execute("SELECT request FROM calls WHERE call_id=?", (_INTERRUPTED,)).fetchone()
    _require(sha256((_CHAT + "\0" + raw).encode()).hexdigest() == receipt["request_sha256"],
             "WideSearch interrupted request changed")
    terminal = json.loads(raw)
    actors = tuple(settled(run, "chat", _CHAT, witnessed_rejection=_INTERRUPTED, rejected_state="http_error"))
    turns = [row for row in actors if row[0].startswith(_INVOCATION + "-")]
    _require([row[0] for row in turns] == [f"{_INVOCATION}-{i:04d}" for i in (1, 2, 3)],
             "Expected the three settled original WideSearch requests")
    operations = _checked_public_observations(turns, terminal, shell_name="exec", decode_output=json.loads)
    _require([row["tool"] for row in operations] == ["public_search"] and operations[0]["result"].get("matches"),
             "Expected an archived successful public search on this development task")
    selected = _read(trust / "selection.json")["snapshots"]
    _require(set(selected) == {"initial", "selected", "checkpoint-1"}, "Unexpected native run selection")
    folder = run / "invocations" / _INVOCATION
    inputs, process, output = (_read(folder / file) for file in ("input.json", "process.json", "result.json"))
    _require(
        inputs["snapshot_id"] == selected["selected"]["id"] and inputs["original_prompt"] == task.question
        and signature(inputs) == output["input_sha256"] and output["document"]["status"] == "error"
        and process["returncode"] == 0 and process["inference_calls"] == 4
        and process["wire_errors"] == [{"error_type": "TransportError", "calls": 4}],
        "The original rate limit does not match the saved selected WideSearch rollout",
    )
    entries = []
    prior_sources = len({row[0].rsplit("-", 1)[0] for row in actors if row[0].startswith("source-")})
    rubrics = tuple(settled(run, "judge", _CHAT))
    _require({row[0].partition("-judge-")[0] for row in rubrics}
             <= {f"widesearch-{index}" for index in range(1, prior_sources + 4)},
             "Unexpected judge receipts for the pending WideSearch arm")
    for i, (role, repetition) in enumerate((("initial", 1), ("initial", 2), ("selected", 1)), 1):
        stem = f"heldout-{role}" + ("-rep2" if repetition == 2 else "")
        saved = trust / f"{stem}.json"
        row, = _read(saved)
        invocation = run / "invocations" / f"{stem}-000001"
        episode = prior_sources + i
        judges, unused = replay_judge([r for r in rubrics if r[0].startswith(f"widesearch-{episode}-judge-")],
                                      budget["per_call_output"])
        count = sum(r[0].startswith(invocation.name + "-") for r in actors)
        verification = verify_web_episode(
            run, benchmark, {task.task_id: task}, judges, episode, invocation, (saved, row), count, miniagent=False)
        with ThreadPoolExecutor(max_workers=1) as executor:
            (snapshot, _, _), proof = executor.submit(asyncio.run, verification).result()
        _require(not unused and snapshot == selected[role]["id"], "Original WideSearch grade changed")
        entries.append({
            "role": role, "repetition": repetition, "snapshot_id": snapshot, "evidence": saved.name,
            "sha256": digest(saved), "reused": False,
            "witnesses": [{"file": name, "sha256": value} for name, value in proof["witnesses"].items()
                          if name.startswith("invocations/")],
        })
    _require({p.name for p in trust.glob("heldout-*.json")} == {item["evidence"] for item in entries},
             "Expected exactly the sealed three WideSearch audit arms")
    tail = PublicChatAuditTail(_ROLE, _INVOCATION, inputs, turns, receipt, terminal, operations=operations,
                               benchmark="widesearch", retry_rate_limit=True)
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "widesearch-rate-limit",
        "source": str(run), "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
        "discarded": {"provider": "provider-chat", "call_id": _INTERRUPTED, "state": "http_error"},
        "audits": {"heldout": {"task_ids": [task.task_id], "source_split_checked": True, "executions": entries}},
        "first_missing_receipt": receipt,
    }, tail
