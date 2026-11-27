"""Bind legacy single-task MiniAgent BFCL traces to their original invocations and grader receipts."""

import argparse
import hashlib
import json
import re
import sqlite3
from pathlib import Path

from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json


def read(path):
    return json.loads(path.read_bytes())


def verify_trace(source, file, snapshot_id, graders, ledger):
    (trace,) = read(file)
    messages = trace["messages"]
    cursor = 0
    witnesses = []
    invocations = sorted((source / "invocations").glob(file.stem + "-[0-9]*"))
    if not invocations or trace["status"] != "finished":
        raise ValueError("Missing completed native invocation")
    for invocation in invocations:
        input_file, result_file, process_file = (
            invocation / name for name in ("input.json", "result.json", "process.json")
        )
        request, result, process = map(read, (input_file, result_file, process_file))
        native = result["document"]["native_result"]
        payload = json.dumps(request, sort_keys=True, default=dict).encode()
        calls = ledger.execute(
            "SELECT count(*) FROM calls WHERE substr(call_id,1,?)=? AND status='success'",
            (len(invocation.name) + 1, invocation.name + "-"),
        ).fetchone()[0]
        end = cursor + 1 + len(native["messages"])
        if (
            process["returncode"] != 0
            or not calls
            or process["inference_calls"] != calls
            or hashlib.sha256(payload).hexdigest() != result["input_sha256"]
            or request["snapshot_id"] != snapshot_id
            or request["prompt"] != native["question"]
            or messages[cursor].get("snapshot_id") != snapshot_id
            or messages[cursor + 1 : end] != native["messages"]
        ):
            raise ValueError(
                "Native invocation differs from the saved trajectory: "
                + invocation.name
            )
        witnesses.extend((input_file, result_file, process_file))
        cursor = end
    event = messages[-1]
    if (
        trace["output"] != native["answer"]
        or event.get("type") != "BFCLVerifier"
        or event.get("snapshot_id") != snapshot_id
        or event.get("task_id") != trace["task"]["task_id"]
    ):
        raise ValueError("Final task, snapshot or output mismatch")
    matching = [
        p
        for p, record in graders
        if record["event"] == event
        and record["handoffs"] + record["tools"] + [event] == messages[cursor:]
    ]
    if len(matching) != 1:
        raise ValueError("Expected one matching independent BFCL verdict")
    witnesses.extend(matching)
    return [
        {"file": str(p.relative_to(source)), "sha256": digest(p)} for p in witnesses
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source = args.source.resolve()
    spec = read(source / "manifest.json")
    if (
        spec["model"] != "deepseek-flash"
        or spec["runs_formal_eval"] is not False
        or spec["source"]["name"] != "bfcl"
        or spec["harness"] != "miniagent"
        or read(source / "status.json")["status"] != "failed"
    ):
        raise ValueError("Expected a terminal BFCL MiniAgent development failure")
    trust = source / "trust"
    snapshots = read(trust / "selection.json")["snapshots"]
    graders = [
        (p, rec)
        for p in sorted((source / "environment-bfcl").glob("*.json"))
        if (rec := read(p))["status"] == "completed"
    ]
    output = {}
    db = source / "provider-chat/deepseek-debug.sqlite3"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as ledger:
        for audit in spec["audits"]:
            name = audit["name"]
            if (trust / (name + "-executions.json")).exists():
                continue
            executions = []
            task_ids = None
            for file in sorted(trust.glob(name + "-*.json")):
                match = re.fullmatch(
                    re.escape(name)
                    + r"-(initial|selected|frozen|checkpoint-[1-9][0-9]*)(?:-rep([1-9][0-9]*))?\.json",
                    file.name,
                )
                if not match:
                    raise ValueError("Unexpected partial file: " + file.name)
                role, rep = match.groups()
                snapshot = snapshots["initial" if role == "frozen" else role]["id"]
                witnesses = verify_trace(source, file, snapshot, graders, ledger)
                ids = [row["task"]["task_id"] for row in read(file)]
                if task_ids is not None and task_ids != ids:
                    raise ValueError("Mismatched task membership")
                task_ids = ids
                executions.append(
                    dict(
                        role=role,
                        repetition=int(rep or 1),
                        snapshot_id=snapshot,
                        evidence=file.name,
                        sha256=digest(file),
                        witnesses=witnesses,
                        reused=False,
                    )
                )
            if executions:
                output[name] = {"task_ids": task_ids, "executions": executions}
    if not output:
        raise ValueError("No partial executions to reconcile")
    write_json(
        args.output,
        {
            "schema": "trustrsi.reconciled-executions.v1",
            "source": str(source),
            "manifest_sha256": digest(source / "manifest.json"),
            "audits": output,
            "model_calls": 0,
        },
    )


if __name__ == "__main__":
    main()
