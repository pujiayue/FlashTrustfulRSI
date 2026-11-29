"""Bind rejected tool replies to the halted native audit attempts that observed them."""

from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3

from .invocation_prefix import signature
from .provenance import digest
from .provider_receipts import verified_http_interruption, verified_invalid_chat_reply


def archived_invalid_tool(source, spec, db, call):
    pair = spec.get("source", {}).get("name"), spec.get("harness")
    if pair in {("officeqa_pro", "openclaw"), ("tau3_banking", "opencode")}:
        return _rejected_initial_snapshot_turn(source, spec, db, call)
    if pair == ("evoagentbench-reasoning-subset", "hermes") and not spec.get("environments"):
        return _completed_source_retry(source, db, call)
    if pair == ("officeqa_pro", "miniagent") and spec.get("algorithm", {}).get("name") == "adas":
        return _rejected_office_candidate(source, db, call)
    if pair == ("officeqa_pro", "hermes") and spec.get("algorithm", {}).get("name") == "gepa":
        return _completed_source_retry(source, db, call, office_candidate=True)
    if (pair == ("evoagentbench-reasoning-subset", "miniagent") and not spec.get("environments")
            and spec.get("algorithm", {}).get("name") == "evoprompt" and spec["algorithm"].get("max_steps") == 1):
        return _rejected_crossover(source, db, call)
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


def archived_http_holdout(source, spec, db, call):
    """Verify a stopped, ungraded native audit before continuing its missing arm."""
    if (
        call['state'] != 'http_error'
        or (spec['source']['name'], spec['harness']) != ('widesearch', 'hermes')
        or db.parent.name != 'provider-chat'
    ):
        return False
    (audit,) = spec['audits']
    name = audit['name']
    identifier = call['call_id']
    match = re.fullmatch(re.escape(name) + r'-initial-000001-([0-9]{4})', identifier)
    trust = source / 'trust'
    if not match or list(trust.glob(f'{name}-*.json')):
        return False
    status = json.loads((source / 'status.json').read_bytes())
    if status['status'] != 'failed':
        return False
    snapshot = json.loads((trust / 'selection.json').read_bytes())['snapshots']['initial']['id']
    path = source / 'invocations' / identifier.rsplit('-', 1)[0]
    inputs, process, result = (
        json.loads((path / filename).read_bytes()) for filename in ('input.json', 'process.json', 'result.json')
    )
    count = int(match[1])
    if (
        inputs['snapshot_id'] != snapshot
        or signature(inputs) != result['input_sha256']
        or result['document']['status'] != 'error'
        or process['returncode'] or process['inference_calls'] != count
        or process['wire_errors'] != [{'error_type': 'TransportError', 'calls': count}]
    ):
        return False
    interruption = verified_http_interruption(db, identifier, 'https://api.deepseek.com/chat/completions')
    return interruption['http_status'] == 402


def _rejected_initial_snapshot_turn(source, spec, db, call):
    name = call.get("call_id", "")
    if call["state"] != "invalid_response" or db.parent.name != "provider-chat":
        return False
    trust = source / "trust"
    benchmark = spec["source"]["name"]
    auditable = [
        audit["name"] for audit in spec["audits"]
        if audit["benchmark"]["name"] == benchmark
        and re.fullmatch(re.escape(audit["name"]) + r"-initial-[0-9]{6}-[0-9]{4}", name)
    ]
    if len(auditable) != 1 or any(trust.glob(auditable[0] + "-*.json")):
        return False
    if json.loads((source / "status.json").read_bytes())["status"] != "failed":
        return False
    invocation = source / "invocations" / name.rsplit("-", 1)[0]
    files = [invocation / path for path in ("input.json", "process.json", "result.json")]
    if not all(path.is_file() for path in files):
        return False
    request, process, result = (json.loads(path.read_bytes()) for path in files)
    selection = json.loads((trust / "selection.json").read_bytes())
    number = int(name.rsplit("-", 1)[1])
    if (
        request["snapshot_id"] != selection["snapshots"]["initial"]["id"]
        or result["input_sha256"] != signature(request)
        or result["document"]["status"] != "error"
        or process["returncode"]
        or process["inference_calls"] != number
        or process["wire_errors"] != [{"error_type": "TransportError", "calls": number}]
    ):
        return False
    return _undeclared_tool_reply(db, name)


def _undeclared_tool_reply(db, name):
    record = verified_invalid_chat_reply(db, name)
    if record is None:
        return False
    error, question, reply = record
    proposed = {t["function"]["name"] for t in reply["message"].get("tool_calls", ())}
    declared = {t["function"]["name"] for t in question.get("tools", ())}
    return error == "ValueError: Provider returned a tool outside the declared call contract" and bool(proposed - declared)


def _rejected_office_candidate(source, db, call):
    name = call.get("call_id", "")
    identity = re.fullmatch(r"(source-[0-9]{6})-([0-9]{4})", name)
    if call["state"] != "invalid_response" or not identity or db.parent.name != "provider-chat":
        return False

    def read(path):
        return json.loads((source / path).read_bytes())

    status = read("status.json")
    if status["status"] != "failed" or status.get("error") != "Incomplete official inference receipts":
        return False
    selection = read("trust/selection.json")
    snapshots = selection["snapshots"]
    if selection["native_policy_unchanged"] is not True or snapshots["initial"] != snapshots["selected"]:
        return False
    invocation = "invocations/" + identity[1]
    inputs, result, process = [read(f"{invocation}/{item}.json") for item in ("input", "result", "process")]
    candidate, parent = inputs["snapshot_id"], snapshots["initial"]["id"]
    native = result["document"]["native_result"]
    if (candidate == parent or inputs["editing"] or signature(inputs) != result["input_sha256"]
            or process["returncode"] or process["inference_calls"] != int(identity[2])
            or not native["stop_reason"].startswith("llm_error:")
            or not _undeclared_tool_reply(db, name)):
        return False
    expected = {"kind": "admit", "parent_id": parent, "candidate_id": candidate, "accepted": False}
    if [event["decision"] for event in read("trust/events.json")
            if event.get("decision", {}).get("candidate_id") == candidate] != [expected]:
        return False
    matching = [trace for path in sorted((source / "trust/native/trajectories").glob("*-candidate.json"))
                if (trace := json.loads(path.read_bytes()))["snapshot_id"] == candidate]
    if len(matching) != 1 or len(matching[0]["trajectories"]) != 1:
        return False
    row, = matching[0]["trajectories"]
    config, *messages, retrieval = row["messages"]
    return (row["status"] == "error" and row["output"] == "" and row["metrics"] == {"accuracy": 0.0}
            and row["error_message"] == native["stop_reason"]
            and config["snapshot_id"] == candidate and messages == native["messages"]
            and retrieval["type"] == "OfficeQACorpus"
            and all(retrieval[key] == value for key, value in inputs["environment"].items()))


def _rejected_crossover(source, db, call):
    """Preserve a truncated, unselected last EvoPrompt child and its untouched holdout."""
    name = call.get("call_id", "")
    if (call["state"] != "invalid_response" or db.parent.name != "provider-chat"
            or not re.fullmatch(r"source-[0-9]{6}-0001", name)):
        return False
    terminal = max((source / "invocations").glob("source-*"), default=None)
    if terminal is None or terminal.name != name.rsplit("-", 1)[0]:
        return False

    def read(path):
        return json.loads((source / path).read_bytes())

    status = read("status.json")
    selection = read("trust/selection.json")
    snapshots = selection["snapshots"]
    events = read("trust/events.json")
    if (status != {"status": "failed", "error_type": "ValueError", "error": "Incomplete official inference receipts"}
            or not selection["native_policy_unchanged"] or snapshots["initial"] != snapshots["selected"]
            or [entry["kind"] for entry in events[-3:]] != ["child", "decision", "decision"]
            or [entry["decision"]["kind"] for entry in events[-2:]] != ["generation", "promote"]
            or events[-1]["decision"].get("accepted") is not False):
        return False
    inputs, process, result = [read(terminal / f"{key}.json") for key in ("input", "process", "result")]
    record = verified_invalid_chat_reply(db, name)
    if not record:
        return False
    error, _, reply = record
    if (error != "ValueError: Empty or truncated completion" or reply.get("finish_reason") != "length"
            or reply["message"].get("tool_calls") or inputs["editing"]
            or inputs["snapshot_id"] == snapshots["initial"]["id"]
            or result["input_sha256"] != signature(inputs) or process["returncode"] or process["inference_calls"] != 1):
        return False
    native = result["document"]["native_result"]
    trace = read(f"trust/native/trajectories/{events[-3]['native_sequence']:05d}-child.json")
    row, = trace["trajectories"]
    return (trace["snapshot_id"] == row["messages"][0]["snapshot_id"] == inputs["snapshot_id"]
            and native["stop_reason"].startswith("llm_error:") and row["status"] == "error"
            and row["error_message"] == native["stop_reason"] and row["messages"][1:] == native["messages"]
            and row["output"] == "" and row["metrics"] == {"accuracy": 0.0})


def _completed_source_retry(source, path, call, *, office_candidate=False):
    name = call.get("call_id", "")
    match = re.fullmatch(r"(source-[0-9]{6})-([0-9]{4})", name)
    if not match or call["state"] != "invalid_response" or path.parent.name != "provider-chat":
        return False
    rejected_turn = int(match[2])
    if rejected_turn < 1 or (not office_candidate and rejected_turn != 1):
        return False
    terminal = json.loads((source / "status.json").read_bytes())
    if terminal.get("error") != "Incomplete official inference receipts":
        return False
    invocation = source / "invocations" / match[1]
    request, process, result = [
        json.loads((invocation / name).read_bytes())
        for name in ("input.json", "process.json", "result.json")
    ]
    document = result["document"]
    if (
        result["input_sha256"] != signature(request)
        or document["status"] != "finished" or not document["output"]
        or process["returncode"]
        or process["wire_errors"] != [{"error_type": "TransportError", "calls": rejected_turn}]
    ):
        return False
    if office_candidate:
        selection = json.loads((source / "trust/selection.json").read_bytes())
        if (not selection["native_policy_unchanged"]
                or request["snapshot_id"] in {row["id"] for row in selection["snapshots"].values()}):
            return False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        (settings,) = db.execute("SELECT value FROM settings").fetchone()
        rows = db.execute(
            "SELECT call_id,status,error,request,response,request_hash FROM calls "
            "WHERE substr(call_id,1,?)=? ORDER BY call_id",
            (len(match[1]) + 1, match[1] + "-"),
        ).fetchall()
    endpoint = "https://api.deepseek.com/chat/completions"
    rejected_index = rejected_turn - 1
    if (
        json.loads(settings)["endpoint"] != endpoint or len(rows) != process["inference_calls"]
        or rejected_turn >= len(rows)
        or [row[1] for row in rows] != ["success"] * rejected_index + ["invalid_response"]
                                      + ["success"] * (len(rows) - rejected_turn)
        or rows[rejected_index][0] != name
        or rows[rejected_index][2] != "ValueError: Empty or truncated completion"
        or rows[rejected_index][3] != rows[rejected_turn][3]
    ):
        return False
    for index, (ident, _, _, body, reply, digest_) in enumerate(rows, 1):
        if (
            ident != f"{match[1]}-{index:04d}"
            or sha256((endpoint + "\0" + body).encode()).hexdigest() != digest_
            or json.loads(body)["model"] != json.loads(reply)["model"]
            or json.loads(body)["model"] != "deepseek-flash"
        ):
            return False
    rejected = json.loads(rows[rejected_index][4])["choices"][0]
    final = json.loads(rows[-1][4])["choices"][0]
    empty_reply = (office_candidate and rejected["finish_reason"] == "stop"
                   and not (rejected["message"].get("content") or "").strip())
    if (
        not (rejected["finish_reason"] == "length" or empty_reply)
        or rejected["message"].get("tool_calls")
        or final["finish_reason"] != "stop" or final["message"]["content"] != document["output"]
    ):
        return False
    for receipt in (source / "trust/native/trajectories").glob("*.json"):
        if office_candidate and not receipt.name.endswith("-candidate_minibatch.json"):
            continue
        for row in json.loads(receipt.read_bytes()).get("trajectories", ()):
            if (row["status"] != "finished" or row["output"] != document["output"]
                    or row["messages"][0]["snapshot_id"] != request["snapshot_id"]):
                continue
            messages = row["messages"][1:]
            if office_candidate:
                if not messages:
                    continue
                event = messages[-1]
                if (event.get("type") != "OfficeQACorpus" or event.get("task_id") != row["task"]["task_id"]
                        or not event.get("operations")):
                    continue
                messages = messages[:-1]
            if messages == document["messages"]:
                return True
    return False
