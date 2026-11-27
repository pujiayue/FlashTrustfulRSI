"""Verify completed Claude Code math rollouts and separately log a discarded SDK turn."""

import json
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from .provenance import digest
from .invocation_prefix import signature


def load(path):
    return json.loads(path.read_bytes())


def discarded_turn(conn, run, trust, pattern):
    failed = conn.execute(
        "SELECT call_id,status,request,response,error FROM calls WHERE status!='success'"
    ).fetchall()
    if not failed:
        return {}
    if len(failed) != 1:
        raise ValueError("Expected exactly one discarded Messages response")
    call, state, request, reply, error = failed[0]
    name = call.rsplit("-", 1)[0]
    if not re.fullmatch(pattern + r"-000001", name):
        raise ValueError("Rejected request belongs outside the audit")
    rejected = run / "invocations" / name
    q, a = json.loads(request), json.loads(reply)
    declared = {tool["name"] for tool in q.get("tools", [])}
    bad = {b["name"] for b in a["content"] if b["type"] == "tool_use"} - declared
    if (
        state != "invalid_response"
        or a.get("stop_reason") != "tool_use"
        or not any(
            error == "ValueError: Provider returned an undeclared Messages tool: " + t
            for t in bad
        )
        or load(rejected / "result.json")["document"]["status"] != "error"
        or (trust / (name.rsplit("-", 1)[0] + ".json")).exists()
    ):
        raise ValueError("Rejected role is not an unfinished undeclared tool request")
    return {
        "discarded": {"provider": "provider-messages", "call_id": call, "state": state}
    }


def reconcile_claude_audit(run):
    run = Path(run).resolve()
    m = load(run / "manifest.json")
    if (
        m["harness"] != "claude_code"
        or m["source"]["name"] not in ("aime", "bbeh")
        or len(m["audits"]) != 1
        or m["audits"][0]["benchmark"]["name"] != m["source"]["name"]
        or m["runs_formal_eval"]
        or m["model"] != "deepseek-flash"
        or load(run / "status.json")["status"] != "failed"
    ):
        raise ValueError(
            "Expected a supported single-domain Claude Code development run"
        )
    audit = m["audits"][0]["name"]
    trust = run / "trust"
    selection = load(trust / "selection.json")["snapshots"]
    pattern = (
        re.escape(audit)
        + r"-(initial|selected|frozen|checkpoint-[1-9][0-9]*)(?:-rep([1-9][0-9]*))?"
    )
    db = run / "provider-messages/deepseek-debug.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        discarded = discarded_turn(conn, run, trust, pattern)
        entries = []
        ids = None
        for p in sorted(trust.glob(audit + "-*.json")):
            match = re.fullmatch(pattern, p.stem)
            if not match:
                raise ValueError("Unexpected partial audit file")
            role, rep = match.groups()
            snap = selection["initial" if role == "frozen" else role]["id"]
            (row,) = load(p)
            invocation = run / "invocations" / (p.stem + "-000001")
            inputs, proc, result = [
                load(invocation / f)
                for f in ("input.json", "process.json", "result.json")
            ]
            doc = result["document"]
            (calls,) = conn.execute(
                "SELECT COUNT(*) FROM calls WHERE substr(call_id,1,?)=? AND status='success'",
                (len(invocation.name) + 1, invocation.name + "-"),
            ).fetchone()
            if (
                proc["returncode"]
                or not calls
                or proc["inference_calls"] != calls
                or signature(inputs) != result["input_sha256"]
                or inputs["snapshot_id"] != snap
                or inputs["editing"]
                or row["task"]["question"] not in inputs["prompt"]
                or doc["status"] != "finished"
                or any(
                    doc[k] != row[k]
                    for k in ("status", "usage", "output", "error_message")
                )
                or row["messages"][0].get("snapshot_id") != snap
                or row["messages"][1:] != doc["messages"]
            ):
                raise ValueError(
                    "Completed math rollout differs from its native witnesses"
                )
            task_ids = [row["task"]["task_id"]]
            if ids and task_ids != ids:
                raise ValueError("Partial rollout membership changed")
            ids = task_ids
            entries.append(
                dict(
                    role=role,
                    repetition=int(rep or 1),
                    snapshot_id=snap,
                    evidence=p.name,
                    sha256=digest(p),
                    reused=False,
                    witnesses=[
                        {"file": str(f.relative_to(run)), "sha256": digest(f)}
                        for f in (
                            invocation / "input.json",
                            invocation / "result.json",
                            invocation / "process.json",
                        )
                    ],
                )
            )
    if not entries:
        raise ValueError("No completed math rollouts")
    return {
        "schema": "trustrsi.reconciled-executions.v1",
        "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"),
        "audits": {audit: {"task_ids": ids, "executions": entries}},
        **discarded,
        "model_calls": 0,
    }
