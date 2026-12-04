"""Recover a JobBench holdout from its original submission and rubric receipts."""

from hashlib import sha256
import json
from pathlib import Path
import re
import shlex
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.first_source_call import _pin_hermes_start, hermes_request
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .jobbench import judge_submission, unpack_submission
from .jobbench_source import (
    JobBenchTargetTail, _JobBenchCodexArchive, _chat_payload, _jobbench_request, rejected_hermes_tool,
)

_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_jobbench_target(invocation, task, snapshot, ledger, *, snapshot_file=None):
    inputs, process, result = (_read(invocation / name) for name in ("input.json", "process.json", "result.json"))
    raw = result["document"]
    replies = [row for row in ledger if row[0].startswith(invocation.name + "-")]
    _require(
        replies and len(replies) == process["inference_calls"] and not process["returncode"]
        and not process["wire_errors"] and signature(inputs) == result["input_sha256"]
        and [row[0] for row in replies] == [f"{invocation.name}-{i:04d}" for i in range(1, len(replies) + 1)]
        and inputs["original_prompt"] == task.question and inputs["environment"]["task_id"] == task.task_id
        and inputs["snapshot_id"] == snapshot
        and raw["status"] == "finished",
        "JobBench target does not match its task, snapshot or settled requests",
    )
    final, = replies[-1][2]["choices"]
    _require(final["finish_reason"] == "stop" and final["message"]["content"] == raw["output"],
             "JobBench target answer differs from the official reply")
    if raw["messages"][0]["snapshot_id"] != snapshot:
        _require(snapshot_file is not None, "JobBench holdout snapshot identity changed")
        saved = native_adapter.snapshots.load_verified(snapshot_file, snapshot_id=snapshot)
        content = {name: sha256(file.content).hexdigest() for name, file in saved.files.items()}
        _require(content == raw["usage"]["trustrsi_materialized_files"],
                 "JobBench candidate checkout differs from its archived snapshot bytes")
    return raw, len(replies)


def _verification(source, task, snapshot, event, raw, row):
    verdict = Path(event["verifier_directory"]).resolve()
    archive = verdict.parent / "submission.tar"
    _require(
        verdict.is_relative_to(source / "environment-jobbench")
        and event["type"] == "HarborVerifier" and event["task_id"] == task.task_id
        and event["task_checksum"] == task.metadata["task_checksum"] and event["snapshot_id"] == snapshot
        and event["judge_model"] == "deepseek-flash" and digest(archive) == event["submission_sha256"]
        and _read(verdict / "verification.json")["status"] == "ok"
        and _read(verdict / "reward.json") == event["rewards"]
        and row["messages"][1:-1] == raw["messages"]
        and all(row[key] == raw[key] for key in ("status", "output", "error_message", "usage")),
        "JobBench saved holdout differs from its native target or verdict",
    )


def _replay_verifier(archive, image, episode, requests, replacement, limit):
    """Run the frozen verifier with official replies already in the ledgers."""
    visited = []

    def invoke(protocol, body, name):
        request, response = requests[name]
        actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
        _require(protocol == "chat" and request == actual and name not in visited,
                 "JobBench verifier replay changed a rubric request")
        visited.append(name)
        return replacement[1] if name == replacement[0] else response

    with TemporaryDirectory(prefix="trustrsi-jobbench-rubric-") as temporary:
        directory = Path(temporary)
        submission, logs = directory / "submission", directory / "logs"
        submission.mkdir()
        logs.mkdir()
        unpack_submission(archive.read_bytes(), submission)
        count = sum(f.is_file() and f.stat().st_size > 0 for f in submission.rglob("*"))
        _require(count > 0, "Recovered JobBench submission is empty")
        provider = SimpleNamespace(budget=SimpleNamespace(per_call_output=limit), invoke=invoke)
        rewards, calls = judge_submission(provider, episode, image, submission, logs, True)
    _require(calls == len(visited) == len(requests) and set(visited) == set(requests),
             "JobBench verifier did not consume the complete rubric ledger")
    return rewards, calls, count


def recover_jobbench_rubric(source, manifest, supplement, invocation, task, snapshot, target_calls):
    """Replay one submission's original verifier using its sealed rubric replies."""
    backup = Path(supplement["directory"]).resolve()
    recovery = backup / "judge-recovery.json"
    proof = _read(recovery)
    pending = _read(backup / "pending-rubric.json")
    status = _read(source / "status.json")
    _require(
        (manifest["source"]["name"], manifest["harness"]) == ("jobbench", "hermes")
        and status["status"] == "failed" and status["error"].startswith("Original JobBench judge failed; inspect ")
        and digest(recovery) == supplement["result_sha256"]
        and Path(pending["run"]).resolve() == source and proof["scope"] == "development_only"
        and proof["model"] == "deepseek-flash" and proof["request_limit"] == proof["model_calls"] == 1,
        "Expected a sealed JobBench holdout interrupted at an independent rubric",
    )
    verifier = Path(status["error"].removeprefix("Original JobBench judge failed; inspect ")).resolve()
    archive = verifier.parent.parent / "submission.tar"
    (environment,) = manifest["environments"]
    images = environment["built_images"][Path(task.env).name]
    _require(
        verifier.is_relative_to(source / "environment-jobbench") and _read(verifier)["status"] == "error"
        and digest(archive) == pending["source_submission_sha256"] == proof["source_submission_sha256"]
        and digest(invocation / "result.json") == pending["source_invocation_sha256"]
        and pending["judge_image"] == images["tests"],
        "Recovered JobBench verdict does not match the native submission",
    )
    call = pending["call_id"]
    episode = call.rsplit("-", 1)[0]
    rejection = verified_invalid_chat_reply(source / "provider-judge/deepseek-debug.sqlite3", call)
    repair, = settled(backup, "judge", _CHAT)
    _require(
        rejection and rejection[0] == "ValueError: Empty or truncated completion"
        and rejection[2]["finish_reason"] == "length" and call == proof["rescored_rubric"] == repair[0]
        and repair[1] == {**rejection[1], "max_tokens": 32768} and rejection[1]["max_tokens"] == 16384,
        "JobBench rubric retry changed more than its witnessed output limit",
    )
    replies = [row for row in settled(source, "judge", _CHAT, witnessed_rejection=call)
               if row[0].rsplit("-", 1)[0] == episode]
    _require(proof["reused_rubrics"] == [{"call_id": row[0], "archive_sha256": row[5]} for row in replies],
             "JobBench original rubric receipts changed")
    requests = {row[0]: (row[1], row[2]) for row in replies}
    requests[call] = (rejection[1], None)
    rewards, calls, files = _replay_verifier(archive, images["tests"], episode, requests, (call, repair[2]), 16384)
    _require(rewards == proof["outcome"], "JobBench offline verifier did not reproduce the recovered score")
    event = {
        "type": "HarborVerifier", "runner": "original JobBench test.sh / verify.py",
        "task_id": task.task_id, "task_checksum": task.metadata["task_checksum"], "snapshot_id": snapshot,
        "judge_model": "deepseek-flash", "judge": {"model_name": "deepseek-flash"}, "judge_calls": calls,
        "submitted_files": files, "submission_sha256": digest(archive), "rewards": rewards,
        "verifier_directory": str(backup / "verifier"), "images": images,
        "target_tool_events_preserved_in_native_messages": True,
    }
    discarded = {"provider": "provider-judge", "call_id": call, "state": "invalid_response"}
    witness = {
        "source_invocation": str(invocation), "recovered_score": rewards["reward"], "target_requests_reused": target_calls,
        "original_rubrics_reused": len(replies), "added_rubric_requests": 1, "model_calls_in_reconstruction": 0,
        "submission_sha256": digest(archive), "judge_recovery_sha256": digest(recovery),
    }
    witness["judge_recovery_directory"] = str(backup)
    return event, discarded, ledger_status(backup / "provider-judge"), witness


def recover_jobbench_audit(source, manifest, supplement):
    """Reattach observed scores to the sealed selection and return missing-arm inputs."""
    audit, = manifest["audits"]
    name = audit["name"]
    benchmark = create_benchmark(audit["benchmark"])
    task, = benchmark.load()["test"]
    snapshots = _read(source / "trust/selection.json")["snapshots"]
    target_ledger = tuple(settled(source, "chat", _CHAT))
    cached = {}
    previous = (("initial", 1), ("initial", 2), ("selected", 1))
    stems = {f"{name}-{role}" + ("-rep2" if repeat == 2 else ""): (role, repeat) for role, repeat in previous}
    _require({p.stem for p in (source / "trust").glob(f"{name}-*.json")} == stems.keys(),
             "Unexpected set of completed JobBench holdouts")
    for stem, (role, repeat) in stems.items():
        snapshot = snapshots[role]["id"]
        invocation = source / "invocations" / f"{stem}-000001"
        raw, _ = verify_jobbench_target(invocation, task, snapshot, target_ledger)
        row, = _read(source / "trust" / f"{stem}.json")
        _require(row["task"] == native_adapter.records.task_record(task), "JobBench holdout membership changed")
        _verification(source, task, snapshot, row["messages"][-1], raw, row)
        original = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
        scored, = benchmark.grade((original,))
        _require(scored.metrics == original.metrics, "JobBench saved native score changed")
        cached[name, role, repeat] = (scored,)

    snapshot = snapshots["selected"]["id"]
    invocation = source / "invocations" / f"{name}-selected-rep2-000001"
    raw, count = verify_jobbench_target(invocation, task, snapshot, target_ledger)
    event, discarded, ledger, witness = recover_jobbench_rubric(
        source, manifest, supplement, invocation, task, snapshot, count)
    record = {**{k: v for k, v in raw.items() if k != "task"}, "messages": [*raw["messages"], event]}
    cached[name, "selected", 2] = benchmark.grade((native_adapter.records.decode(record, task=task),))
    return cached, discarded, ledger, witness


def verify_empty_jobbench_arm(source, manifest, audit, arm, executions):
    """Keep an original empty verdict while allowing a development submission probe."""
    _require(
        _read(source / "status.json")["status"] == "completed" and manifest["source"]["name"] == "jobbench"
        and audit["benchmark"]["name"] == "jobbench"
        and set(arm) == {"audit", "role", "repetition", "sha256"},
        "JobBench submission probe requires a complete native development audit",
    )
    original, = (entry for entry in executions if (entry.role, entry.repetition) == (arm["role"], arm["repetition"]))
    witness = source / "trust" / original.evidence
    _require(digest(witness) == arm["sha256"], "Original JobBench submission probe evidence changed")
    row, = original.rows
    event = row.messages[-1]
    _require(
        row.status == "finished" and row.metrics["reward"] == 0
        and event["type"] == "HarborVerifier" and event["submitted_files"] == 0
        and type(event["judge_calls"]) is int and event["judge_calls"] >= 0
        and event["rewards"]["reward"] == 0,
        "Only a witnessed empty submission is eligible for a separate development probe",
    )
    if event["judge_calls"]:
        verdict = Path(event["verifier_directory"]).resolve()
        archive = (verdict.parent / "submission.tar").resolve()
        environment = source.resolve() / "environment-jobbench"
        _require(
            verdict.is_relative_to(environment) and archive.is_relative_to(environment)
            and digest(archive) == event["submission_sha256"]
            and _read(verdict / "verification.json")["status"] == "ok"
            and _read(verdict / "reward.json") == event["rewards"],
            "Judged empty JobBench submission differs from the sealed verdict",
        )
        with tarfile.open(archive) as submission:
            _require(
                all(member.isdir() or (member.isfile() and member.size == 0) for member in submission),
                "Judged empty JobBench submission contains a nonempty file or unsupported member",
            )
    return {
        "scope": "development_submission_probe", "original_evidence": str(witness),
        "original_sha256": arm["sha256"], "original_reward": 0, "original_submitted_files": 0,
        "original_judge_calls": event["judge_calls"],
        "role": original.role, "repetition": original.repetition, "snapshot_id": original.snapshot_id,
    }


_LISTING_COMMAND = re.compile(r"(?:^|[;&\n] *)ls -la(?=$|[ &;\n])")
_LISTING_ROW = re.compile(
    r"^([d-][rwx-]{9} +[0-9]+ +root +root) +([0-9]+) +[A-Z][a-z]{2} +[0-9]{1,2} +[0-9:]+ (.+)$"
)
_HERMES_PATH_PEEK = "ls /workspace 2>&1; ls / 2>&1; ls /tmp 2>&1 | head"
_HERMES_REQUEST_PEEK = "ls -la /workspace; ls -la /workspace/environment; cat /workspace/request.json 2>&1 | head -50"
_TASK_SHELL_PREFIX = "cd /workspace && python environment/tool.py task_shell "


def _normalized_task_shell_receipt(command, receipt):
    if not command or not command.startswith(_TASK_SHELL_PREFIX):
        return None
    try:
        argument, = shlex.split(command.removeprefix(_TASK_SHELL_PREFIX))
        instructions = json.loads(argument)
        outer = json.loads(receipt)
        inner = json.loads(outer["output"])
    except (ValueError, TypeError, KeyError, IndexError):
        return None
    if (not isinstance(instructions, dict) or set(instructions) != {"command"}
            or not isinstance(instructions["command"], str) or not isinstance(inner, dict)
            or not isinstance(inner.get("output"), str)):
        return None
    commands = instructions["command"].splitlines()
    image_listing = bool(commands and commands[-1] == "ls -la /tmp/*.png")
    prints_clock = commands.count("import datetime; print(datetime.datetime.now())") == 1
    if not (image_listing or prints_clock):
        return None
    lines = []
    for line in inner["output"].splitlines(keepends=True):
        row = _LISTING_ROW.match(line) if image_listing else None
        if row and re.fullmatch(r"/tmp/[A-Za-z0-9_.-]+\.png", row[3]):
            line = f"{row[1]} {row[2]} <sandbox mtime> {row[3]}" + ("\n" if line.endswith("\n") else "")
        elif prints_clock and re.fullmatch(r"20\d\d-\d\d-\d\d \d\d:\d\d:\d\d\.\d{6}\n", line):
            line = "<sandbox clock>\n"
        lines.append(line)
    return {**outer, "output": {**inner, "output": "".join(lines)}}


def _hermes_listing_request(request, transport_size, source_dir=None):
    """Ignore native container listing times and the witnessed transport manifest size."""
    system = request["messages"][0]["content"]
    temporary = {}
    for prefix in ("checkout", "flashrsi-hermes", "flashrsi-hermes-shell"):
        names = re.findall(rf"/tmp/({prefix}-[a-z0-9_]{{8}})/", system)
        if len(set(names)) == 1:
            temporary[names[0]] = f"<native {prefix}>"
    request = hermes_request(request)
    listings, peeks, transport_reads, commands, messages = set(), set(), set(), {}, []
    for message in request["messages"]:
        for call in message.get("tool_calls") or ():
            fn = call["function"]
            if fn["name"] == "terminal":
                command = json.loads(fn["arguments"])["command"]
                commands[call["id"]] = command
                if _LISTING_COMMAND.search(command):
                    listings.add(call["id"])
                if command == _HERMES_PATH_PEEK:
                    peeks.add(call["id"])
                if command == _HERMES_REQUEST_PEEK:
                    transport_reads.add(call["id"])
        call_id = message.get("tool_call_id")
        if message.get("role") == "tool" and (task_observation := _normalized_task_shell_receipt(
                commands.get(call_id), message["content"])) is not None:
            message = {**message, "content": task_observation}
        elif message.get("role") == "tool" and call_id in listings | peeks:
            body = json.loads(message["content"])
            lines = body.get("output", "").splitlines(keepends=True)
            if call_id in peeks:
                indices = [i for i, line in enumerate(lines) if line.rstrip("\n") in temporary]
                if (len(indices) == len(temporary) == 3 and indices == list(range(indices[0], indices[0] + 3))
                        and {lines[i].rstrip("\n") for i in indices} == temporary.keys()):
                    lines[indices[0]:indices[-1] + 1] = sorted(
                        temporary[lines[i].rstrip("\n")] + "\n" for i in indices)
            else:
                in_listing = False
                for i, line in enumerate(lines):
                    if source_dir and call_id in transport_reads:
                        observed = f'    "source_dir": {json.dumps(source_dir, ensure_ascii=False)},\n'
                        if line == observed:
                            lines[i] = '    "source_dir": "<verified transport source>",\n'
                    row = _LISTING_ROW.match(line) if in_listing else None
                    if row:
                        metadata, size, name = row.groups()
                        if name == "request.json" and int(size) == transport_size:
                            size = "<transport manifest>"
                        lines[i] = f"{metadata} {size} <sandbox mtime> {name}" + ("\n" if line.endswith("\n") else "")
                    else:
                        in_listing = bool(re.fullmatch(r"total [0-9]+\n", line))
            message = {**message, "content": {**body, "output": "".join(lines)}}
        messages.append(message)
    return {**request, "messages": messages}


def _same_hermes_jobbench_request(actual, expected, payload, original):
    def normalize(request, inputs):
        size = len(json.dumps(inputs, ensure_ascii=False, indent=2, default=dict).encode())
        return _hermes_listing_request(request, size, inputs["config"]["source_dir"])

    return normalize(actual, payload) == normalize(expected, original)


class JobBenchAuditTail(JobBenchTargetTail):
    """Match a sealed Hermes tool prefix before the first unbilled holdout request."""

    def __init__(self, role, inputs, requests):
        super().__init__(inputs, requests)
        self.role = role
        self.invocation = f"{role}-000001"
        self.next_request = f"{self.invocation}-{len(requests) + 1:04d}"
        self.sealed_ids = frozenset(row[0] for row in requests)
        self.dispatched = False

    def same_request(self, actual, expected, payload):
        return _same_hermes_jobbench_request(actual, expected, payload, self.inputs)

    def prepare_boundary(self, protocol, body, payload):
        return body

    def bind(self, directory, payload, invoke):
        def dispatch(protocol, body, request_id):
            if not self.dispatched:
                _require(request_id == self.next_request, "Unexpected first unbilled JobBench holdout request")
                body = self.prepare_boundary(protocol, body, payload)
                self.dispatched = True
            else:
                _require(request_id != self.next_request, "Cannot repeat the JobBench continuation boundary")
            _require(request_id not in self.sealed_ids, "Cannot bill a sealed JobBench holdout request")
            return invoke(protocol, body, request_id=request_id)

        return super().bind(directory, payload, dispatch)


class JobBenchToolContractTail(JobBenchAuditTail):
    """Replay the settled prefix and replace only its rejected tool-name reply."""

    rejected_tool_contract = True

    def __init__(self, inputs, requests, rejected_request, *, role="source"):
        super().__init__(role, inputs, requests)
        self.rejected_request = rejected_request

    def same_request(self, actual, expected, payload):
        return super().same_request(_pin_hermes_start(actual, expected), expected, payload)

    def bind(self, directory, payload, invoke):
        def with_archived_start(protocol, body, request_id=None):
            _require(protocol == "chat", "Expected the original Hermes chat transport")
            return invoke(protocol, _pin_hermes_start(body, self.rejected_request), request_id=request_id)

        return super().bind(directory, payload, with_archived_start)

    def prepare_boundary(self, protocol, body, payload):
        _require(protocol == "chat" and self.same_request(
            _chat_payload(body), self.rejected_request, payload,
        ), "Rebuilt JobBench request differs at the rejected tool boundary")
        return {**body, "messages": [*body["messages"], {
            "role": "user",
            "content": "Use only the declared tools. If a shell is needed, use the terminal tool. "
                       "If the requested files are ready, return the final response.",
        }]}


class JobBenchOpenCodeAuditTail(JobBenchAuditTail):
    """Use OpenCode's workspace request contract at the same holdout boundary."""

    def same_request(self, actual, expected, payload):
        return _jobbench_opencode_request(actual, payload) == _jobbench_opencode_request(expected, self.inputs)


def _jobbench_opencode_request(request, payload):
    """Normalize known reads of runtime metadata, leaving task data and tool calls exact."""
    request = _jobbench_request(request)
    workspace_files = len(json.dumps(payload, ensure_ascii=False, indent=2, default=dict).encode())
    commands = {}
    messages = []
    for message in request["messages"]:
        for call in message.get("tool_calls") or ():
            tool = call["function"]
            if tool["name"] == "bash":
                commands[call["id"]] = json.loads(tool["arguments"]).get("command")
        if message.get("role") == "tool":
            command = commands.get(message.get("tool_call_id"))
            content = message["content"]
            if command in {"pwd; echo $SHELL; which python python3 bash", "pwd; echo hi"}:
                content = re.sub(r"\A/tmp/flashrsi-opencode-[a-z0-9_]{8}/work(?=\n|$)",
                                 "<native OpenCode workdir>", content, count=1)
            if command in {"ls -la /; echo ---; ls -la /workspace 2>&1 | head", "ls -la /workspace"}:
                content = _JobBenchCodexArchive._normalize_directory_listing(content, workspace_files)
            elif command and command.endswith("; ls -la /tmp/utl_p2.png"):
                content = _JobBenchCodexArchive._normalize_directory_listing(content)
            elif command and _lists_jobbench_output(command):
                content = _normalize_jobbench_output_listing(content)
            message = {**message, "content": content}
        messages.append(message)
    return {**request, "messages": messages}


def _lists_jobbench_output(command):
    prefix = "cd /workspace; python environment/tool.py task_shell "
    leading, marker, args = command.rpartition(prefix)
    if not marker or (leading and not (leading.startswith("ls ") and leading.endswith("; "))):
        return False
    try:
        parts = shlex.split(args)
        task = json.loads(parts[0]) if len(parts) == 1 else None
    except ValueError:
        return False
    inner = task.get("command") if isinstance(task, dict) else None
    return isinstance(inner, str) and inner.endswith((
        "; ls -la /workspace/output",
        "&& ls -la /workspace/output/_scratch",
        "&& ls -la /tmp/up* && base64 -w0 /tmp/up-2.png > /tmp/up.b64 && wc -c /tmp/up.b64",
    ))


def _normalize_jobbench_output_listing(content):
    body = content.rstrip("\n")
    prefix, separator, final = body.rpartition("\n")
    try:
        result = json.loads(final)
    except ValueError:
        return content
    if not isinstance(result, dict) or not isinstance(result.get("output"), str):
        return content
    output = _JobBenchCodexArchive._normalize_directory_listing(result["output"])
    metadata = json.dumps({**result, "output": output}, ensure_ascii=False)
    return prefix + separator + metadata + content[len(body):]


def reconcile_jobbench_budget_audit(source):
    """Regrade the three finished arms and reopen only the witnessed missing response."""
    source = Path(source).resolve()
    trust = source / "trust"
    manifest = _read(source / "manifest.json")
    state = _read(source / "status.json")
    audit, = manifest["audits"]
    schedule = manifest["audit_schedule"]
    method_harness = manifest["algorithm"]["name"], manifest["harness"]
    tails = {
        ("gepa", "hermes"): JobBenchAuditTail,
        ("evoprompt", "opencode"): JobBenchOpenCodeAuditTail,
        ("rrsi", "hermes"): JobBenchToolContractTail,
    }
    tail_type = tails.get(method_harness)
    tool_rejected = tail_type is JobBenchToolContractTail
    error = state.get("error", "")
    if tool_rejected:
        stopped = error.startswith("Native trajectory failed:") and "TransportError" in error
    elif method_harness == ("gepa", "hermes"):
        stopped = "BudgetExceeded" in error
    else:
        stopped = error.startswith("Native trajectory failed: Client error '400 Bad Request'")
    _require(
        manifest["source"]["name"] == audit["benchmark"]["name"] == "jobbench" and tail_type is not None
        and manifest["scope"] == "development_only" and manifest["model"] == "deepseek-flash"
        and manifest["formal_data_used"] is False
        and manifest["runs_formal_eval"] is False and state["status"] == "failed"
        and stopped and not manifest.get("resume_from")
        and (schedule["repeats"], schedule["frozen_repeats"]) == (2, 1),
        "Expected a sealed native JobBench holdout budget stop",
    )
    name = audit["name"]
    task, = create_benchmark(audit["benchmark"]).load()["test"]
    _require(manifest["input_membership"][name] == [task.task_id]
             and not any(task.task_id in ids for ids in manifest["input_membership"]["source"].values()),
             "JobBench holdout membership changed")
    snapshots = _read(trust / "selection.json")["snapshots"]
    missing_role = f"{name}-selected-rep2"
    invocation = f"{missing_role}-000001"
    interrupted = source / "invocations" / invocation
    inputs, process, result = (_read(interrupted / file) for file in ("input.json", "process.json", "result.json"))
    rejection = None
    rejected_call = f"{invocation}-{process['inference_calls']:04d}" if tool_rejected else None
    if rejected_call:
        reply = verified_invalid_chat_reply(source / "provider-chat/deepseek-debug.sqlite3", rejected_call)
        rejection = rejected_hermes_tool(reply, expected_name="build_csv_placeholder")
        _require(rejection is not None, "Expected the sealed non-executed JobBench tool-name reply")
    ledger = tuple(settled(source, "chat", _CHAT, witnessed_rejection=rejected_call))
    roles = (("initial", 1), ("initial", 2), ("selected", 1))
    entries = []
    for role, repeat in roles:
        stem = f"{name}-{role}" + (f"-rep{repeat}" if repeat > 1 else "")
        archive = trust / f"{stem}.json"
        folder = source / "invocations" / f"{stem}-000001"
        snapshot = snapshots[role]["id"]
        raw, _ = verify_jobbench_target(folder, task, snapshot, ledger, snapshot_file=trust / f"{role}.json")
        row, = _read(archive)
        event = row["messages"][-1]
        _verification(source, task, snapshot, event, raw, row)
        verdict = Path(event["verifier_directory"])
        files = (folder / "input.json", folder / "result.json", folder / "process.json",
                 verdict.parent / "submission.tar", verdict / "verification.json", verdict / "reward.json")
        entries.append({
            "role": role, "repetition": repeat, "snapshot_id": snapshot, "evidence": archive.name,
            "sha256": digest(archive), "reused": False,
            "witnesses": [{"file": str(file.relative_to(source)), "sha256": digest(file)} for file in files],
        })
    _require({p.name for p in trust.glob(f"{name}-*.json")} == {r["evidence"] for r in entries},
             "Expected exactly the three complete JobBench holdout arms")
    requests = [r for r in ledger if r[0].startswith(invocation + "-")]
    count = len(requests)
    stop_type = "TransportError" if tool_rejected else "BudgetExceeded"
    _require(
        {p.name for p in (source / "invocations").glob(f"{name}-*")} ==
        {f'{r["evidence"].removesuffix(".json")}-000001' for r in entries} | {invocation}
        and count > 0 and not process["returncode"] and result["document"]["status"] == "error"
        and process["inference_calls"] == count + 1
        and process["wire_errors"] == [{"error_type": stop_type, "calls": count + 1}]
        and signature(inputs) == result["input_sha256"] and inputs["snapshot_id"] == snapshots["selected"]["id"]
        and inputs["original_prompt"] == task.question and inputs["environment"]["task_id"] == task.task_id
        and [r[0] for r in requests] == [f"{invocation}-{i:04d}" for i in range(1, count + 1)]
        and all(r[2]["choices"][0]["finish_reason"] == "tool_calls" for r in requests),
        "JobBench archive does not end at the witnessed missing holdout response",
    )
    tail = (JobBenchToolContractTail(inputs, requests, rejection, role=missing_role) if tool_rejected
            else tail_type(missing_role, inputs, requests))
    index = {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "jobbench-audit-budget",
        "source": str(source), "manifest_sha256": digest(source / "manifest.json"), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
        "interruption": {"next_request": tail.next_request, "settled_requests": count,
                         "invocation_sha256": digest(interrupted / "input.json"),
                         "stop_sha256": digest(interrupted / "process.json")},
    }
    if rejected_call:
        index["discarded"] = {"provider": "provider-chat", "call_id": rejected_call, "state": "invalid_response"}
    return index, tail
