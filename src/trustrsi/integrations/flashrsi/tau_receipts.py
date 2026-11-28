"""Reconcile a complete τ audit episode before retrying a rejected tool turn."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled

_CHAT = "https://api.deepseek.com/chat/completions"
_ENVIRONMENTS = {"tau2": "tau2-retail", "tau3_banking": "tau3-banking"}


def _load(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _invocation(run, name, snapshot):
    path = run / "invocations" / name
    files = [path / file for file in ("input.json", "process.json", "result.json")]
    inputs, process, result = map(_load, files)
    _require(
        inputs["snapshot_id"] == snapshot
        and not inputs["editing"]
        and inputs["environment"] == {"native_tool_transport": "text"}
        and signature(inputs) == result["input_sha256"]
        and not process["returncode"],
        "The τ target invocation did not match its sealed text-turn request",
    )
    native = result["document"]["native_result"]
    _require(native["question"] == inputs["prompt"], "The τ turn prompt changed")
    return files, process, native


def _audit_episodes(run, environment, row, snapshot, *, expected_receipt=None):
    event = row["messages"][-1]
    directory = run / ("environment-" + environment)
    candidates = (expected_receipt,) if expected_receipt else directory.glob("*.json")
    (receipt,) = (
        p
        for p in candidates
        if (doc := _load(p))["status"] == "completed"
        and all(doc.get(k) == v for k, v in event.items())
    )
    saved = _load(receipt)
    _require(
        event["type"] == "Tau2Simulator"
        and event["task_id"] == row["task"]["task_id"]
        and event["task_checksum"] == row["task"]["metadata"]["task_checksum"]
        and event["snapshot_id"] == snapshot
        and event["reward"] == row["metrics"]["reward"]
        and not saved["timeout"]
        and not saved["child_exit"]
        and not saved["inference_failures"],
        "The saved τ episode requires a complete native verdict",
    )
    sequence = int(receipt.stem)
    for role in ("simulator", "judge"):
        rows = settled(run, role, _CHAT)
        matching = [c for c, *_ in rows if c.startswith(f"tau2-{sequence}-{role}-")]
        _require(
            len(matching) == saved["role_calls"].get(role, 0),
            f"Missing isolated τ {role} receipts",
        )
    return receipt


def reconcile_tau_audit(run):
    """Bind completed audit arms to their native simulator and target receipts."""
    run = Path(run).resolve()
    manifest = _load(run / "manifest.json")
    benchmark = manifest["source"]["name"]
    (audit,) = manifest["audits"]
    (config,) = manifest["environments"]
    environment = _ENVIRONMENTS.get(benchmark)
    _require(
        environment is not None
        and (manifest["harness"] in ("miniagent", "pi")
             or (manifest["harness"] == "opencode" and benchmark == "tau3_banking"))
        and manifest["model"] == "deepseek-flash"
        and not manifest["runs_formal_eval"]
        and audit["benchmark"]["name"] == benchmark
        and config["name"] == environment + "-native-runtime"
        and _load(run / "status.json")["status"] == "failed",
        "Expected an interrupted native τ development audit",
    )
    if manifest["harness"] != "miniagent":
        repeats = manifest.get("audit_schedule", {}).get("repeats", 1)
        return _reconcile_snapshot_audit(run, audit["name"], environment, repeats)
    name = audit["name"]
    trust = run / "trust"
    archive = trust / f"{name}-initial.json"
    _require(
        list(trust.glob(f"{name}-*.json")) == [archive],
        "This τ continuation requires just the independently completed initial arm",
    )
    snapshots = _load(trust / "selection.json")["snapshots"]
    (row,) = _load(archive)
    initial, selected = (snapshots[key]["id"] for key in ("initial", "selected"))
    episode = _audit_episodes(run, environment, row, initial)
    witness_paths = [episode]
    turns = [
        m["trajectory"]
        for m in row["messages"]
        if m.get("type") == "Tau2AgentExecution"
    ]
    _require(bool(turns) and row["status"] == "finished", "Missing sealed target turns")
    database = run / "provider-chat/deepseek-debug.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        (settings,) = db.execute("SELECT value FROM settings").fetchone()
        _require(
            json.loads(settings)["endpoint"] == _CHAT, "Unexpected τ target endpoint"
        )
        for index, turn in enumerate(turns, 1):
            inv = f"{name}-initial-{index:06d}"
            files, process, native = _invocation(run, inv, initial)
            (count,) = db.execute(
                "SELECT COUNT(*) FROM calls WHERE substr(call_id,1,?)=? AND status='success'",
                (len(inv) + 1, inv + "-"),
            ).fetchone()
            _require(
                count > 0
                and process["inference_calls"] == count
                and native["stop_reason"] == "completed"
                and turn["status"] == "finished"
                and turn["output"] == native["answer"]
                and turn["messages"][0]["snapshot_id"] == initial
                and turn["messages"][1:] == native["messages"],
                "The archived τ target turn did not match its execution receipt",
            )
            witness_paths.extend(files)
        invocation = f"{name}-selected-000001"
        call = invocation + "-0001"
        (_, process, native) = _invocation(run, invocation, selected)
        (failure,) = db.execute(
            "SELECT call_id,status,error,request,response,request_hash FROM calls WHERE status!='success'"
        ).fetchall()
    ident, state, error, request, response, checksum = failure
    q, a = json.loads(request), json.loads(response)
    allowed = {tool["function"]["name"] for tool in q.get("tools", ())}
    used = {
        tool["function"]["name"]
        for tool in a["choices"][0]["message"].get("tool_calls", ())
    }
    _require(
        ident == call
        and state == "invalid_response"
        and error
        == "ValueError: Provider returned a tool outside the declared call contract"
        and sha256((_CHAT + "\0" + request).encode()).hexdigest() == checksum
        and q["model"] == a["model"] == "deepseek-flash"
        and bool(used - allowed)
        and process["inference_calls"] == 1
        and native["stop_reason"].startswith("llm_error:"),
        "The selected arm was not interrupted by the recorded undeclared tool",
    )
    return {
        "schema": "trustrsi.reconciled-executions.v1",
        "reconciler": "tau-text",
        "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"),
        "audits": {
            name: {
                "task_ids": [row["task"]["task_id"]],
                "executions": [
                    {
                        "role": "initial",
                        "repetition": 1,
                        "snapshot_id": initial,
                        "evidence": archive.name,
                        "sha256": digest(archive),
                        "reused": False,
                        "witnesses": [
                            {"file": str(path.relative_to(run)), "sha256": digest(path)}
                            for path in witness_paths
                        ],
                    }
                ],
            }
        },
        "discarded": {"provider": "provider-chat", "call_id": call, "state": state},
        "model_calls": 0,
    }


def snapshot_turn(run, invocation, snapshot, *, expected_errors=()):
    files = tuple(
        run / "invocations" / invocation / name
        for name in ("input.json", "process.json", "result.json")
    )
    inputs, process, result = map(_load, files)
    _require(
        inputs["snapshot_id"] == snapshot
        and signature(inputs) == result["input_sha256"]
        and process["returncode"] == 0
        and tuple(process["wire_errors"]) == expected_errors,
        "Snapshot harness turn does not match its sealed request",
    )
    return files, process, result["document"]


def _arm_name(name, role, repetition):
    suffix = "" if repetition == 1 else f"-rep{repetition}"
    return f"{name}-{role}{suffix}"


def _completed_snapshot_arm(run, db, name, role, repetition, snapshot, environment, receipt):
    stem = _arm_name(name, role, repetition)
    archive = run / "trust" / f"{stem}.json"
    (row,) = _load(archive)
    witness_paths = [_audit_episodes(run, environment, row, snapshot, expected_receipt=receipt)]
    turns = [
        message["trajectory"]
        for message in row["messages"]
        if message.get("type") == "Tau2AgentExecution"
    ]
    prefix = stem + "-"
    invocations = [
        path for path in (run / "invocations").glob(prefix + "*")
        if re.fullmatch(re.escape(prefix) + r"[0-9]{6}", path.name)
    ]
    _require(
        row["status"] == "finished"
        and turns
        and len(turns) == len(invocations),
        "Incomplete saved snapshot arm",
    )
    for index, turn in enumerate(turns, 1):
        invocation = prefix + f"{index:06d}"
        files, process, document = snapshot_turn(run, invocation, snapshot)
        provider_rows = db.execute(
            "SELECT call_id,status,request_hash,request,response FROM calls "
            "WHERE substr(call_id,1,?)=? ORDER BY call_id",
            (len(invocation) + 1, invocation + "-"),
        ).fetchall()
        _require(
            process["inference_calls"] == len(provider_rows) > 0
            and all(
                call == f"{invocation}-{i:04d}"
                and state == "success"
                and sha256((_CHAT + "\0" + request).encode()).hexdigest() == signature_
                and json.loads(request)["model"] == json.loads(response)["model"]
                == "deepseek-flash"
                for i, (call, state, signature_, request, response) in enumerate(provider_rows, 1)
            )
            and turn["status"] == document["status"] == "finished"
            and turn["messages"][0]["snapshot_id"] == snapshot
            and turn["messages"][1:] == document["messages"]
            and all(turn[key] == document[key] for key in ("task", "output", "metrics")),
            "A saved snapshot turn does not match its official responses",
        )
        witness_paths.extend(files)
    return row["task"]["task_id"], {
        "role": role,
        "repetition": repetition,
        "snapshot_id": snapshot,
        "evidence": archive.name,
        "sha256": digest(archive),
        "reused": False,
        "witnesses": [
            {"file": str(path.relative_to(run)), "sha256": digest(path)}
            for path in witness_paths
        ],
    }


def _reconcile_snapshot_audit(run, name, environment, repeats):
    trust = run / "trust"
    roles = [(role, rep) for role in ("initial", "selected") for rep in range(1, repeats+1)]
    _require(
        {p.name for p in trust.glob(f"{name}-*.json")}
        == {_arm_name(name, role, rep) + ".json" for role, rep in roles},
        "Expected complete initial and selected arms preceding a failed frozen control",
    )
    snapshots = _load(trust / "selection.json")["snapshots"]
    receipts = [None] * len(roles)
    if repeats > 1:
        # The frozen runner emits all initial repetitions, then selected, then
        # frozen. Equivalent simulator verdicts can occur on multiple episodes.
        manifest = _load(run / "manifest.json")
        (task_id,) = manifest["input_membership"][name]
        source_task_ids = {
            task for tasks in manifest["input_membership"]["source"].values() for task in tasks
        }
        episodes = [
            (path, row)
            for path in sorted((run / ("environment-" + environment)).glob("*.json"))
            if (row := _load(path))["task_id"] == task_id
        ]
        _require(
            task_id not in source_task_ids
            and [row["status"] for _, row in episodes] == ["completed"] * len(roles) + ["failed"]
            and episodes[-1][1]["snapshot_id"] == snapshots["initial"]["id"],
            "Expected consecutive, disjoint audit episodes before the frozen control failed",
        )
        receipts = [path for path, _ in episodes[:-1]]
    database = run / "provider-chat/deepseek-debug.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        (settings,) = db.execute("SELECT value FROM settings").fetchone()
        _require(json.loads(settings)["endpoint"] == _CHAT, "Unexpected snapshot endpoint")
        entries = [
            _completed_snapshot_arm(run, db, name, role, rep, snapshots[role]["id"], environment, receipt)
            for (role, rep), receipt in zip(roles, receipts, strict=True)
        ]
        (failure,) = db.execute(
            "SELECT call_id,status,error,request,response,request_hash FROM calls WHERE status!='success'"
        ).fetchall()
    call, state, *_ = failure
    match = re.fullmatch(re.escape(name) + r"-frozen-[0-9]{6}-([0-9]{4})", call)
    _require(match, "The rejected snapshot call is outside the missing control arm")
    invocation = call.rsplit("-", 1)[0]
    call_number = int(match[1])
    _, process, document = snapshot_turn(
        run, invocation, snapshots["initial"]["id"],
        expected_errors=({"error_type": "TransportError", "calls": call_number},),
    )
    verify_rejected_snapshot_turn(failure, process, document, call_number)
    task_ids = {task_id for task_id, _ in entries}
    _require(len(task_ids) == 1, "Retained snapshot arms use different tasks")
    return {
        "schema": "trustrsi.reconciled-executions.v1",
        "reconciler": "tau-text",
        "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"),
        "audits": {name: {
            "task_ids": sorted(task_ids),
            "executions": [entry for _, entry in entries],
        }},
        "discarded": {"provider": "provider-chat", "call_id": call, "state": state},
        "model_calls": 0,
    }


def verify_rejected_snapshot_turn(receipt, process, document, call_number):
    _, state, error, request, response, checksum = receipt
    _require(
        state == "invalid_response"
        and error == "ValueError: Provider returned a tool outside the declared call contract"
        and sha256((_CHAT + "\0" + request).encode()).hexdigest() == checksum
        and document["status"] == "error"
        and process["inference_calls"] == call_number,
        "The archived turn did not stop at the recorded tool rejection",
    )
    q, a = json.loads(request), json.loads(response)
    allowed = {tool["function"]["name"] for tool in q.get("tools", ())}
    returned = {call["function"]["name"] for call in a["choices"][0]["message"]["tool_calls"]}
    _require(
        q["model"] == a["model"] == "deepseek-flash" and bool(returned - allowed),
        "The archived response does not show an undeclared tool",
    )
