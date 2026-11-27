"""Bind a rejected tool reply to an already archived, failed MiniAgent audit unit."""

from contextlib import closing
import json
import re
import sqlite3

from .invocation_prefix import signature
from .provenance import digest


def archived_invalid_tool(source, spec, db, call):
    if (
        call["state"] != "invalid_response"
        or spec.get("harness") != "miniagent"
        or spec.get("source", {}).get("name") != "aime"
        or spec.get("environments")
        or db.parent.name != "provider-chat"
    ):
        return False
    ident = call.get("call_id", "")
    match = re.fullmatch(r"([\w-]+)-000001-(\d{4})", ident)
    if not match:
        return False
    stem, number = match.groups()
    invocation = source / "invocations" / (stem + "-000001")

    def load(path):
        return json.loads(path.read_bytes())

    for audit in spec["audits"]:
        manifest = source / "trust" / (audit["name"] + "-executions.json")
        if not manifest.is_file():
            continue
        unit = next(
            (
                e
                for e in load(manifest)["executions"]
                if e["evidence"] == stem + ".json"
            ),
            None,
        )
        if unit is None:
            continue
        trace = manifest.parent / unit["evidence"]
        if digest(trace) != unit["sha256"]:
            return False
        (row,) = load(trace)
        original = load(invocation / "input.json")
        result = load(invocation / "result.json")
        native = result["document"]["native_result"]
        proc = load(invocation / "process.json")
        if (
            row["status"] != "error"
            or not native["stop_reason"].startswith("llm_error:")
            or row["error_message"] != native["stop_reason"]
            or original["editing"]
            or original["snapshot_id"] != unit["snapshot_id"]
            or row["messages"][1:] != native["messages"]
            or row["messages"][0].get("snapshot_id") != unit["snapshot_id"]
            or result["input_sha256"] != signature(original)
            or proc["returncode"]
            or proc["inference_calls"] != int(number)
        ):
            return False
        with closing(
            sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        ) as conn:
            record = conn.execute(
                "SELECT error,response FROM calls WHERE call_id=? AND status='invalid_response'",
                (ident,),
            ).fetchone()
        if record is None or not record[1]:
            return False
        for tool in json.loads(record[1])["choices"][0]["message"].get(
            "tool_calls", []
        ):
            try:
                json.loads(tool["function"]["arguments"])
            except json.JSONDecodeError as exc:
                if record[0] == f"JSONDecodeError: {exc}":
                    return True
    return False
