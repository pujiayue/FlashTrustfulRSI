"""Reconcile a complete τ audit episode before retrying a rejected tool turn."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL, native_inference_payload

from .tau2 import recorded_turn_usage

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


def _audit_episodes(run, environment, row, snapshot, *, expected_receipt=None, reused_simulator=0,
                    simulator_rejection=None):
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
        rows = settled(run, role, _CHAT, witnessed_rejection=simulator_rejection if role == "simulator" else None,
                       rejected_state="http_error")
        matching = [c for c, *_ in rows if c.startswith(f"tau2-{sequence}-{role}-")]
        _require(
            len(matching) + (reused_simulator if role == "simulator" else 0)
            == saved["role_calls"].get(role, 0),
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
    hermes_retry = (benchmark == 'tau3_banking' and manifest['harness'] == 'hermes'
                    and manifest['algorithm']['name'] == 'evoprompt'
                    and (manifest.get('invocation_prefix', {}).get('banking_rejected_tool_tail') is True
                         or bool(manifest.get('resume_from', {}).get('reconciled_index'))))
    first_banking_arm = (benchmark == 'tau3_banking'
                         and (manifest['algorithm']['name'], manifest['harness']) in {
                             ('gepa', 'opencode'), ('ahe', 'hermes'), ('darwinx', 'pi'),
                         }
                         and manifest['scope'] == 'development_only' and not manifest['formal_data_used']
                         and not (run / 'trust' / f"{audit['name']}-initial.json").exists())
    codex_banking = (benchmark == 'tau3_banking' and manifest['harness'] == 'codex'
                     and manifest['algorithm']['name'] == 'ace'
                     and manifest.get('invocation_prefix', {}).get('banking_rejected_codex_tool_tail') is True
                     and manifest['scope'] == 'development_only' and not manifest['formal_data_used'])
    codex_clock_stop = (benchmark == 'tau3_banking' and manifest['harness'] == 'codex'
                        and manifest['algorithm']['name'] == 'darwinx'
                        and manifest['scope'] == 'development_only' and manifest['formal_data_used'] is False
                        and not manifest.get('resume_from'))
    claude_clock_stop = (benchmark == 'tau3_banking' and manifest['harness'] == 'claude_code'
                         and manifest['algorithm']['name'] == 'rrsi'
                         and manifest['scope'] == 'development_only' and manifest['formal_data_used'] is False
                         and not manifest.get('resume_from'))
    later_banking_arm = (benchmark == 'tau3_banking'
                         and (manifest['algorithm']['name'], manifest['harness']) in {
                             ('ahe', 'openclaw'), ('arbor', 'pi'), ('rrsi', 'hermes'), ('evoprompt', 'pi'),
                         }
                         and manifest['scope'] == 'development_only' and not manifest['formal_data_used'])
    banking_audit_condition = (manifest.get('verified_frozen_source') or {}).get('audit_condition', {})
    frozen_banking_tail = (
        benchmark == 'tau3_banking'
        and (manifest['harness'] == 'hermes' or (manifest['algorithm']['name'], manifest['harness']) == ('ahe', 'pi'))
        and (manifest.get('frozen') or manifest.get('resumed_frozen_audit') is True)
        and banking_audit_condition.get('benchmark') == 'tau3_banking'
        and banking_audit_condition.get('frozen_audit_max_steps') == config.get('max_steps')
        and manifest['scope'] == 'development_only' and not manifest['formal_data_used']
    )
    banking_tail = (hermes_retry or first_banking_arm or codex_banking or codex_clock_stop or claude_clock_stop
                    or later_banking_arm or frozen_banking_tail)
    _require(
        environment is not None
        and (manifest["harness"] in ("miniagent", "pi")
             or (manifest["harness"] == "opencode" and benchmark == "tau3_banking")
             or banking_tail)
        and manifest["model"] == "deepseek-flash"
        and not manifest["runs_formal_eval"]
        and audit["benchmark"]["name"] == benchmark
        and config["name"] == environment + "-native-runtime"
        and _load(run / "status.json")["status"] == "failed",
        "Expected an interrupted native τ development audit",
    )
    if banking_tail:
        return _reconcile_banking_audit(run, manifest, audit['name'], environment)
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


def snapshot_turn(run, invocation, snapshot, *, expected_errors=(), native_messages=False):
    files = tuple(
        run / "invocations" / invocation / name
        for name in ("input.json", "process.json", "result.json")
    )
    inputs, process, result = map(_load, files)
    if native_messages:
        valid_process = (
            not expected_errors and set(process) == {'returncode', 'stderr', 'inference_calls'}
            and isinstance(inputs.get('original_prompt'), str)
        )
    else:
        errors = process.get('wire_errors')
        valid_process = isinstance(errors, list) and tuple(errors) == expected_errors
    _require(
        inputs["snapshot_id"] == snapshot
        and signature(inputs) == result["input_sha256"]
        and process["returncode"] == 0
        and valid_process,
        "Snapshot harness turn does not match its sealed request",
    )
    return files, process, result["document"]


def _arm_name(name, role, repetition):
    suffix = "" if repetition == 1 else f"-rep{repetition}"
    return f"{name}-{role}{suffix}"


def _messages_turn_receipts(run, invocation, count, cap, provider_rows):
    """Account for paid Messages and SDK token counts explicitly rejected on the host."""
    by_id = {row[0]:row for row in provider_rows}
    receipts = []
    for index in range(1, count+1):
        path = run/'provider-messages'/f'{invocation}-native-{index:04d}.json'
        native = _load(path)
        call = by_id.pop(f'{invocation}-{index:04d}', None)
        if call is None:
            _require(native == {
                'path': '/v1/messages/count_tokens?beta=true', 'error_type': 'ValueError',
                'error': 'Only native Messages inference is exposed',
            }, 'Missing provider request is not a documented local token count rejection')
        else:
            _require(native.get('path','').split('?',1)[0] == '/v1/messages'
                     and set(native) == {'path','body'}, 'Unexpected native Messages request receipt')
            request, _ = native_inference_payload(native['body'],cap)
            _require(request == json.loads(call[3]), 'Native Messages request differs from the official ledger')
        receipts.append(path)
    _require(not by_id and bool(provider_rows), 'Unexpected official Messages calls in this target turn')
    return receipts


def _completed_snapshot_arm(run, db, name, role, repetition, snapshot, environment, receipt,
                            *, tail=None, endpoint=_CHAT, simulator_rejection=None):
    stem = _arm_name(name, role, repetition)
    archive = run / "trust" / f"{stem}.json"
    (row,) = _load(archive)
    reused_simulator = len(tail.simulator_rows) if tail else 0
    reused_targets = tuple(document for _, document in tail.turns) if tail else ()
    witness_paths = [_audit_episodes(run, environment, row, snapshot, expected_receipt=receipt,
                                     reused_simulator=reused_simulator, simulator_rejection=simulator_rejection)]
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
        and len(turns) == len(invocations) + len(reused_targets)
        and all(_same_replayed_turn(turn, doc)
                for turn, doc in zip(turns[:len(reused_targets)], reused_targets, strict=True)),
        "Incomplete or changed saved snapshot arm",
    )
    messages_cap = _load(run/'manifest.json')['budget']['per_call_output'] if endpoint == MESSAGES_URL else None
    for index, turn in enumerate(turns[len(reused_targets):], 1):
        invocation = prefix + f"{index:06d}"
        files, process, document = snapshot_turn(run, invocation, snapshot,
                                                  native_messages=endpoint == MESSAGES_URL)
        provider_rows = db.execute(
            "SELECT call_id,status,request_hash,request,response FROM calls "
            "WHERE substr(call_id,1,?)=? ORDER BY call_id",
            (len(invocation) + 1, invocation + "-"),
        ).fetchall()
        if messages_cap is not None:
            witness_paths.extend(_messages_turn_receipts(
                run,invocation,process['inference_calls'],messages_cap,provider_rows))
        else:
            _require(process['inference_calls'] == len(provider_rows) > 0 and all(
                row[0] == f'{invocation}-{i:04d}' for i,row in enumerate(provider_rows,1)),
                'Snapshot turn does not match the official provider sequence')
        _require(
            all(
                state == "success"
                and sha256((endpoint + "\0" + request).encode()).hexdigest() == signature_
                and json.loads(request)["model"] == json.loads(response)["model"]
                == "deepseek-flash"
                for _,state,signature_,request,response in provider_rows
            )
            and _same_snapshot_turn(turn, document, snapshot),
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


def _same_replayed_turn(turn, document):
    return turn == document or turn == {**document, 'usage': recorded_turn_usage(document['usage'])}


def _same_snapshot_turn(turn, document, snapshot):
    return (
        turn["status"] == document["status"] == "finished"
        and turn["messages"][0]["snapshot_id"] == snapshot
        and turn["messages"][1:] == document["messages"]
        and all(turn[key] == document[key] for key in ("task", "output", "metrics"))
    )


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


def load_banking_audit_tail(run, index):
    """Verify the sealed episode used by the Banking continuation."""
    from .tau_bank_tail import BankingRejectedToolTail, BankingSimulatorRetryTail

    spec = index['banking_audit_tail']
    episode = run/'environment-tau3-banking'/f"{spec['episode']:06d}.json"
    _require(digest(episode) == spec['sha256'], 'Banking audit interruption receipt changed')
    rejected = index['discarded']
    if rejected['provider'] == 'provider-simulator':
        return BankingSimulatorRetryTail(run, _load(episode), spec['episode'], spec['role'], rejected['call_id'])
    if rejected['provider'] == 'provider-messages':
        from .tau_bank_messages import BankingMessagesEpisode

        return BankingMessagesEpisode(run, _load(episode), spec['episode'], rejected)
    if rejected['provider'] == 'provider-responses':
        from .runtime.responses import DeepSeekResponsesProvider

        target_route = ('responses', DeepSeekResponsesProvider.endpoint)
        if spec.get('target_rejection') == 'undeclared_banking_clock':
            return BankingRejectedToolTail(run, _load(episode), spec['episode'], 1, rejected, target_route=target_route)
        return BankingRejectedToolTail(
            run, _load(episode), spec['episode'], 1, rejected,
            target_route=target_route,
            retry_note=("\n\nThe previous response was truncated. Continue from the observed dialogue. "
                        "Keep reasoning concise, use only the declared tools, and finish the current turn."),
        )
    return BankingRejectedToolTail(run, _load(episode), spec['episode'], 1, rejected)


def _reconcile_banking_audit(run, manifest, name, environment):
    """Bind finished Banking executions and the next interrupted text episode."""
    from trustrsi.evidence.audit import load_reconciled_manifests
    from trustrsi.core.types import AuditSchedule
    from trustrsi.protocols.frozen import execution_plan

    trust = run/'trust'
    snapshots = _load(trust/'selection.json')['snapshots']
    schedule = AuditSchedule(**manifest['audit_schedule'])
    checkpoints = {int(role[11:]): value for role, value in snapshots.items() if role.startswith('checkpoint-')}
    arms = [(role, rep) for role, repeats, _ in execution_plan(
        schedule, snapshots['initial'], snapshots['selected'], checkpoints)
        for rep in range(1, repeats + 1)]
    files = {p.name for p in trust.glob(f'{name}-*.json')}
    _require(len(files) < len(arms)
             and files == {_arm_name(name, role, rep) + '.json' for role, rep in arms[:len(files)]},
             'Expected a contiguous prefix of completed Banking executions')
    inherited = []
    previous_tail = None
    if parent := manifest.get('resume_from'):
        parent_path = Path(parent['directory']).resolve()
        _require(parent_path != run and digest(parent_path/'manifest.json') == parent['manifest_sha256'],
                 'Banking parent manifest changed')
        prior = load_reconciled_manifests(parent, parent_path, [name], ancestors=frozenset({run}))[name]
        inherited = [{**{key: value for key, value in row.items() if key != 'witnesses'}, 'inherited': True}
                     for row in prior['executions']]
        parent_index = _load(Path(parent['reconciled_index']['path']))
        if 'banking_audit_tail' in parent_index:
            previous_tail = (parent_index['banking_audit_tail']['role'], load_banking_audit_tail(parent_path, parent_index))

    (task_id,) = manifest['input_membership'][name]
    source_ids = {task for split in manifest['input_membership']['source'].values() for task in split}
    episodes = [(p, row) for p in sorted((run/f'environment-{environment}').glob('*.json'))
                if (row := _load(p))['task_id'] == task_id]
    _require(task_id not in source_ids and len(inherited) <= len(files)
             and [row['status'] for _, row in episodes] == ['completed'] * (len(files) - len(inherited)) + ['failed'],
             'Missing disjoint Banking audit receipts')
    role, rep = arms[len(files)]
    stem = _arm_name(name, role, rep)
    snapshot = snapshots['initial' if role == 'frozen' else role]['id']
    path, failure = episodes[-1]
    simulator_stop = (manifest['algorithm']['name'], manifest['harness'], role) == ('evoprompt', 'pi', 'frozen')
    simulator_rejection = None
    if simulator_stop:
        episode = int(path.stem)
        number = failure['role_calls']['simulator'] + 1
        simulator_rejection = f'tau2-{episode}-simulator-{number}'
        response = verified_http_interruption(run/'provider-simulator/deepseek-debug.sqlite3',
                                              simulator_rejection, _CHAT)
        _require(response['http_status'] == 429
                 and failure['inference_failures'] == [{'role': 'simulator', 'error_type': 'TransportError'}]
                 and failure['native_error'] == 'litellm.BadGatewayError: BadGatewayError: OpenAIException - Error code: 502',
                 'Expected an official simulator rate limit on the frozen control')
    _require(failure['snapshot_id'] == snapshot and not failure['timeout'] and not failure['child_exit']
             and (simulator_stop or (not failure['inference_failures']
                                     and failure['native_error'] == 'Tau Target turn failed (RuntimeError)'))
             and (previous_tail is None or previous_tail[0] != stem),
             'The Banking audit must stop at a new native target episode')
    codex = manifest['harness'] == 'codex'
    claude = manifest['harness'] == 'claude_code'
    provider = 'provider-responses' if codex else 'provider-messages' if claude else 'provider-chat'
    if codex:
        from .runtime.responses import DeepSeekResponsesProvider

        endpoint = DeepSeekResponsesProvider.endpoint
    else:
        endpoint = MESSAGES_URL if claude else _CHAT
    database = run/provider/'deepseek-debug.sqlite3'
    entries = list(inherited)
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as db:
        (settings,) = db.execute('SELECT value FROM settings').fetchone()
        _require(json.loads(settings)['endpoint'] == endpoint, 'Unexpected Banking audit endpoint')
        for (saved_role, saved_rep), (receipt, _) in zip(
                arms[len(inherited):len(files)], episodes[:-1], strict=True):
            saved_stem = _arm_name(name, saved_role, saved_rep)
            saved_snapshot = snapshots['initial' if saved_role == 'frozen' else saved_role]['id']
            tail = previous_tail[1] if previous_tail and previous_tail[0] == saved_stem else None
            saved_task_id, entry = _completed_snapshot_arm(
                run, db, name, saved_role, saved_rep, saved_snapshot, environment, receipt, tail=tail,
                endpoint=endpoint, simulator_rejection=simulator_rejection)
            _require(task_id == saved_task_id, 'The retained Banking audit changed task')
            entries.append(entry)
        if simulator_stop:
            _require(not db.execute("SELECT 1 FROM calls WHERE status!='success' LIMIT 1").fetchone(),
                     'The frozen simulator stop must not discard target calls')
            index = {
                'schema': 'trustrsi.reconciled-executions.v1', 'reconciler': 'tau-text', 'source': str(run),
                'manifest_sha256': digest(run/'manifest.json'), 'model_calls': 0,
                'audits': {name: {'task_ids': [task_id], 'executions': entries}},
                'discarded': {'provider': 'provider-simulator', 'call_id': simulator_rejection,
                              'state': 'http_error'},
                'banking_audit_tail': {'role': stem, 'episode': int(path.stem), 'sha256': digest(path)},
            }
            load_banking_audit_tail(run, index)
            return index
        (rejected,) = db.execute(
            "SELECT call_id,status,error,request,response,request_hash FROM calls WHERE status!='success'").fetchall()
    call, state, *_ = rejected
    ordinal = 2 if claude else 1
    _require(re.fullmatch(re.escape(stem)+rf'-[0-9]{{6}}-{ordinal:04d}', call),
             'Only the next missing Banking execution can be resumed')
    boundary = {'role': stem, 'episode': int(path.stem), 'sha256': digest(path)}
    if not claude:
        _, process, document = snapshot_turn(run, call.rsplit('-', 1)[0], snapshot,
                                             expected_errors=({'error_type':'TransportError','calls':1},))
        if codex:
            from .runtime.codex_archive import CodexResponseArchive

            archive_rejection = ('undeclared_banking_clock' if manifest['algorithm']['name'] == 'darwinx'
                                 else 'max_output_tokens')
            archive = CodexResponseArchive(run, call.rsplit('-', 1)[0], manifest['budget']['per_call_output'],
                                           rejected_call=call, rejection=archive_rejection)
            _require(len(archive.entries) == process['inference_calls'] == 1 and document['status'] == 'error',
                     'Expected the Codex rejection on the first request of the interrupted turn')
            if archive_rejection == 'undeclared_banking_clock':
                boundary['target_rejection'] = archive_rejection
        else:
            verify_rejected_snapshot_turn(rejected, process, document, 1)
    index = {
        'schema': 'trustrsi.reconciled-executions.v1', 'reconciler': 'tau-text', 'source': str(run),
        'manifest_sha256': digest(run/'manifest.json'),
        'audits': {name: {'task_ids': [task_id], 'executions': entries}} if entries else {},
        'discarded': {'provider': provider, 'call_id': call, 'state': state},
        'banking_audit_tail': boundary,
        'model_calls': 0,
    }
    if claude:
        load_banking_audit_tail(run, index)
    return index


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
