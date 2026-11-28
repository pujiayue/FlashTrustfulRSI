"""Reconcile a complete τ audit episode before retrying a rejected tool turn."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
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


def _audit_episodes(run, environment, row, snapshot):
    event = row["messages"][-1]
    directory = run / ("environment-" + environment)
    (receipt,) = (
        p
        for p in directory.glob("*.json")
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
    """Bind the single sealed MiniAgent baseline to its native simulator and turn receipts."""
    run = Path(run).resolve()
    manifest = _load(run / "manifest.json")
    benchmark = manifest["source"]["name"]
    (audit,) = manifest["audits"]
    (config,) = manifest["environments"]
    environment = _ENVIRONMENTS.get(benchmark)
    _require(
        environment is not None
        and manifest["harness"] == "miniagent"
        and manifest["model"] == "deepseek-flash"
        and not manifest["runs_formal_eval"]
        and audit["benchmark"]["name"] == benchmark
        and config["name"] == environment + "-native-runtime"
        and _load(run / "status.json")["status"] == "failed",
        "Expected an interrupted native τ development audit",
    )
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
