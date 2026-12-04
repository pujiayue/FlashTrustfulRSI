"""Resume one native frozen control after verifying the four original grades."""

from pathlib import Path
import json
import re
import shlex
from threading import Lock
import yaml

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json

from . import create_benchmark, native_adapter
from .deepswe import DeepSWEEnvironment
from .jobbench_audit import _verification, verify_jobbench_target
from .jobbench_source import _chat_payload
from .library_source import read, require
from .runtime.codex_archive import CodexResponseArchive
from .runtime.codex_audit_tail import CodexAuditTail
from .runtime.pi_replay import (
    normalize_pi_request, pi_sandbox_paths, relocate_arguments, replay_pi_reply, sealed_pi_tool_tail,
)
from .runtime.responses import DeepSeekResponsesProvider
from .swe_source_recovery import _DeepSWEReadArchive, DeepSweAheCodexOutputContinuation

_CHAT = "https://api.deepseek.com/chat/completions"
_ROLE = "heldout-frozen"
_INVOCATION = f"{_ROLE}-000001"
_ROLES = (("initial", 1), ("initial", 2), ("selected", 1), ("selected", 2))


def _ordered_reads(handler, plans, position, boundary, *, strict):
    """Run archived read batches in their original order inside the live checkout."""
    require(handler is not None, "The sealed read continuation requires a real task workspace")
    lock = Lock()
    observed = {}

    def rank(row):
        expected = row[2]
        if isinstance(expected, int):
            return -expected, False
        return -expected.get("remaining_operations", -1), "error" in expected

    for plan in plans.values():
        require(len({key for key, _, _ in plan}) == len(plan), "Concurrent library reads must have distinct arguments")
        plan.sort(key=rank)

    def call(body):
        turn = position()
        if turn >= boundary or (turn not in plans and not strict):
            with lock:
                require(not any(observed.values()), "Unconsumed original library observations")
            return handler(body)
        key = signature(body)
        with lock:
            require(turn in plans and any(key == item[0] for item in plans[turn]),
                    "Unexpected task read before the sealed continuation")
            if turn not in observed:
                observed[turn] = {}
                for checksum, request, expected in plans[turn]:
                    result = handler(request)
                    if isinstance(expected, int):
                        require(result.get("remaining_operations") == expected and isinstance(result.get("content"), str),
                                "The native library read changed after archived shell output filtering")
                    else:
                        require(result == expected, "The native library read changed from its archived result")
                    observed[turn][checksum] = result
            require(key in observed[turn], "A native tool attempted to repeat a replayed read")
            return observed[turn].pop(key)

    return call


class _FinalCodexReadArchive(_DeepSWEReadArchive):
    """Only replay reads from the frozen JavaScript library checkout."""

    _LISTINGS = ("pwd && ls -la && git status --short --branch",
                 "ls -la; find . -maxdepth 2 -type f | head -40; which node npm yarn pnpm || true")
    _SEARCHES = (
        r'grep -n "getMap\|getText\|typeMapSet\|typeMapDelete\|applyUpdateV2\|export const transact" '
        'src/ytype.js src/utils/Doc.js src/utils/updates.js src/utils/Transaction.js | head -80',
        r'grep -n "constructor (\|getMap\|this.share\|setAttr\|deleteAttr\|applyDelta" '
        'src/ytype.js src/utils/Doc.js | head -120',
    )

    @staticmethod
    def _rebase_workdir(item, current, replacement):
        if item.get("type") in {"function_call", "custom_tool_call"}:
            require(item.get("name") == "exec_command", "Unexpected tool in the sealed DeepSWE control")
            command = json.loads(item["arguments"])["cmd"]
            if command not in (*_FinalCodexReadArchive._LISTINGS, *_FinalCodexReadArchive._SEARCHES):
                parts = shlex.split(command)
                require(parts[:2] == ["python", "/workspace/environment/tool.py"]
                        and (parts[2:] in (["--list"], ["--describe", "library_files"])
                             or (len(parts) == 4 and parts[2] == "library_files"
                                 and json.loads(parts[3]).get("operation") in {"list", "read", "find"})),
                        "The archived library control contains a command outside its checked read set")
        return CodexResponseArchive._rebase_workdir(item, current, replacement)

    @staticmethod
    def _normalize_command_output(call, output, root, *, request_size=None):
        output = CodexResponseArchive._normalize_command_output(call, output, root)
        if root and json.loads(call["arguments"]).get("cmd") in _FinalCodexReadArchive._LISTINGS:
            output = CodexResponseArchive._normalize_scratch_listing(output, root)
        return output


class _FinalCodexControl(CodexAuditTail):
    def bind_tool_handler(self, handler):
        plan = {}
        entries = self.archive.entries
        for turn, ((_, reply, _), (next_request, _, _)) in enumerate(zip(entries, entries[1:]), 1):
            results = {item["call_id"]: item["output"] for item in next_request["input"]
                       if item["type"] == "function_call_output"}
            reads = []
            for item in reply["output"]:
                if item["type"] != "function_call":
                    continue
                parts = shlex.split(json.loads(item["arguments"])["cmd"])
                if len(parts) != 4 or parts[:3] != ["python", "/workspace/environment/tool.py", "library_files"]:
                    continue
                body = {"name": "library_files", "arguments": json.loads(parts[3])}
                output = json.loads(results[item["call_id"]].split("\nOutput:\n", 1)[1])
                reads.append((signature(body), body, output))
            if reads:
                plan[turn] = reads
        return _ordered_reads(handler, plan, lambda: self.archive.position, len(entries), strict=True)

    def verify(self, directory):
        require(self.used, "The final control did not reach its original Codex interruption")
        write_json(directory / "continued-frozen-control.json", {
            "original": self.source, "first_new_request": self.interrupted, "reused": self.replayed,
        })


class _FinalPiControl:
    role, invocation = _ROLE, _INVOCATION

    def __init__(self, inputs, process, native, calls, benchmark):
        self.inputs, self.calls = inputs, calls
        self.benchmark = benchmark
        self.cap = len(calls)
        require(self.cap == inputs["config"]["max_turns"] == process["inference_calls"] == 64
                and not process["wire_errors"] and native["error_message"] == "Pi reached max_turns",
                "Expected the old Pi native turn limit with only settled responses")
        self.boundary = {**calls[-1][1], "messages": [
            *calls[-1][1]["messages"], *sealed_pi_tool_tail(native, calls[-1][2]),
        ]}
        self.replayed = []
        self.dispatched = False

    @property
    def used(self):
        return self.dispatched

    def prepare_target_config(self, config):
        require(config["max_turns"] == self.cap, "The frozen Pi control changed its original turn limit")
        return {**config, "max_turns": self.cap + 8}

    def bind_tool_handler(self, handler):
        if self.benchmark != "deepswe":
            return self.bind_jobbench_clock(handler)
        plan = {}
        for turn, (_, _, reply, *_) in enumerate(self.calls[:-1], 1):
            tools = reply["choices"][0]["message"].get("tool_calls") or []
            if len(tools) != 2:
                continue
            results = {part["tool_call_id"]: part["content"] for part in self.calls[turn][1]["messages"]
                       if part["role"] == "tool"}
            reads = []
            for item in tools:
                fn = item["function"]
                if fn["name"] != "bash":
                    break
                words = shlex.split(json.loads(fn["arguments"])["command"])
                if words[:3] != ["python", "/workspace/environment/tool.py", "library_files"]:
                    break
                body = {"name": "library_files", "arguments": json.loads(words[3])}
                if body["arguments"].get("operation") not in {"list", "read", "find"}:
                    break
                try:
                    result = json.loads(results[item["id"]])
                except json.JSONDecodeError:
                    result = {
                        (21, "src/structs/ContentType.js"): 16,
                        (23, "src/structs/Item.js"): 14,
                    }.get((turn, body["arguments"].get("path")))
                    if result is None or body["arguments"]["operation"] != "read":
                        break
                if not isinstance(result, int) and (
                    not isinstance(result, dict) or type(result.get("remaining_operations")) is not int
                ):
                    break
                reads.append((signature(body), body, result))
            else:
                plan[turn] = reads
        return _ordered_reads(handler, plan, lambda: len(self.replayed), self.cap+1, strict=False)

    def bind_jobbench_clock(self, handler):
        """Preserve a single observed clock reading from the archived document task."""
        turn = 63
        reply = self.calls[turn-1][2]["choices"][0]["message"]["tool_calls"]
        (tool,) = reply
        command = json.loads(tool["function"]["arguments"])["command"]
        require(tool["function"]["name"] == "bash" and _JOBBENCH_CLOCK in command,
                "The JobBench clock tool differs from the archived task")
        (resp,) = [message["content"] for message in self.calls[turn][1]["messages"]
                   if message["role"] == "tool" and message["tool_call_id"] == tool["id"]]
        readout = json.loads(resp)

        def call(body):
            if len(self.replayed) != turn:
                return handler(body)
            require(body == {"name": "task_shell", "arguments": {"command": _JOBBENCH_CLOCK}},
                    "The replay expected only the original JobBench date lookup")
            actual = handler(body)
            require(re.fullmatch(_CLOCK_OUTPUT, actual["output"])
                    and re.fullmatch(_CLOCK_OUTPUT, readout["output"])
                    and {**actual, "output": readout["output"]} == readout,
                    "The replayed JobBench date lookup changed")
            return readout

        return call

    def compare(self, body):
        normalized = normalize_pi_request(body)
        listings = {}
        scratch_names = {}
        for label, path in pi_sandbox_paths(body).items():
            folder = Path(path)
            scratch_names[folder.parent.name if folder.name == "work" else folder.name] = label
        scratch_listings = set()
        component_lists = set()
        mount_receipts = set()
        messages = []
        for message in normalized["messages"]:
            if message["role"] == "assistant" and message.get("tool_calls"):
                # Pi's streamed terminal turn does not keep empty content or transport indexes.
                message = {key: value for key, value in message.items()
                           if key not in ("content", "reasoning_content") or value not in ("", None)}
                message["tool_calls"] = [
                    {k: v for k, v in call.items() if k != "index" or v != i}
                    for i, call in enumerate(message["tool_calls"])
                ]
                if self.benchmark == "deepswe" and _pi_mount_observation(message):
                    runtime = str(Path(pi_sandbox_paths(body)["<pi workdir>"]).parent)
                    message = relocate_arguments(message, {runtime: "<pi runtime>"})
                    mount_receipts.update(call["id"] for call in message["tool_calls"])
            for call in message.get("tool_calls") or ():
                tool = call["function"]
                if tool["name"] == "bash":
                    command = json.loads(tool["arguments"]).get("command")
                    listing = _pi_listing(command)
                    if listing:
                        listings[call["id"]] = listing
                    if command and (command == "ls /tmp" or command.endswith("; ls /tmp")):
                        scratch_listings.add(call["id"])
                    if command == _PI_COMPONENT_LIST:
                        component_lists.add(call["id"])
            if message["role"] == "tool" and (listing := listings.get(message["tool_call_id"])):
                files, in_json = listing
                raw = message["content"]
                result = json.loads(raw) if in_json else None
                text = result["output"] if in_json else raw
                names = "|".join(re.escape(name) for name in files)
                text = re.sub(_PI_MTIME + rf"(?= (?:{names})$)", r"\1<isolated mtime>", text)
                if in_json:
                    text = json.dumps({**result, "output": text}, ensure_ascii=False, sort_keys=True)
                message = {**message, "content": text}
            if message["role"] == "tool" and message["tool_call_id"] in component_lists:
                text = message["content"]
                start = re.search(r"(?m)^(?:runtime|config|instructions|profile):$", text)
                if start:
                    components = yaml.safe_load(text[start.start():])
                    require(isinstance(components, dict), "Expected the native Pi component mapping")
                    message = {**message, "content": text[:start.start()] + json.dumps(components, sort_keys=True)}
            if message["role"] == "tool" and message["tool_call_id"] in mount_receipts:
                text = re.sub(_PI_MTIME + r"(?= (?:\.{1,2}|work)$)", r"\1<isolated mtime>", message["content"])
                text = re.sub(r"(?m)^overlay / overlay .+$", lambda line: re.sub(
                    r"(/overlay2/)(?:l/[A-Z0-9]{26}|[a-f0-9]{64})(?=[:/,]|$)",
                    r"\1<isolated layer>", line[0],
                ), text)
                message = {**message, "content": text}
            if message["role"] == "tool" and message["tool_call_id"] in scratch_listings:
                lines = message["content"].splitlines(keepends=True)
                text = "".join(scratch_names.get(line.rstrip("\n"), line.rstrip("\n"))
                               + ("\n" if line.endswith("\n") else "") for line in lines)
                message = {**message, "content": text}
            messages.append(message)
        return {**normalized, "messages": messages}

    def bind(self, directory, payload, invoke):
        config = payload["config"]
        original = {**config, "source_dir": self.inputs["config"]["source_dir"], "max_turns": self.cap}
        require(directory.name == self.invocation and config["max_turns"] == self.cap + 8
                and {**payload, "config": original} == self.inputs, "The frozen Pi control changed its task or snapshot")

        def match(request_id, expected_id, current, archived, reason, *, boundary=False):
            matches_id = request_id == expected_id
            if matches_id and boundary:
                current = _terminal_tool_arguments(current)
                archived = _terminal_tool_arguments(archived)
            observed = self.compare(current) if matches_id else None
            expected = self.compare(archived) if matches_id else None
            if not matches_id or observed != expected:
                write_json(directory / "frozen-pi-replay-mismatch.json", {
                    "expected_request_id": expected_id,
                    "matched_archive_requests": len(self.replayed),
                    "failure": "normalized_request_mismatch" if matches_id else "request_id_mismatch",
                    "expected_normalized_sha256": signature(expected) if matches_id else None,
                    "observed_normalized_sha256": signature(observed) if matches_id else None,
                })
                raise ValueError(reason)

        def resume(protocol, body, request_id=None):
            position = len(self.replayed)
            number = position + 1
            current = _chat_payload(body)
            require(protocol == "chat" and isinstance(request_id, str) and request_id.startswith(self.invocation + "-"),
                    "Unexpected transport during the sealed Pi control")
            if position < self.cap:
                call, request, answer, _, _, checksum = self.calls[position]
                match(request_id, call, current, request, f"Pi request diverged from the frozen archive at {call}")
                self.replayed.append({"call": call, "request_sha256": checksum})
                reply = replay_pi_reply(answer, request, current)
                choice, = reply["choices"]
                if self.benchmark == "deepswe" and _pi_mount_observation(choice["message"]):
                    old = str(Path(pi_sandbox_paths(request)["<pi workdir>"]).parent)
                    new = str(Path(pi_sandbox_paths(current)["<pi workdir>"]).parent)
                    choice["message"] = relocate_arguments(choice["message"], {old: new})
                return reply
            boundary = f"{self.invocation}-{number:04d}"
            if not self.dispatched:
                match(request_id, boundary, current, self.boundary,
                      "Pi did not recreate the tool observations at its original turn limit", boundary=True)
                self.dispatched = True
                write_json(directory / "continued-frozen-pi.json",
                           {"first_new_request": boundary, "reused": self.replayed})
            else:
                require(request_id > boundary, "A resumed Pi request referred to a sealed turn")
            return invoke(protocol, body, request_id=request_id)

        return resume

    def verify(self, directory):
        require(self.used and len(self.replayed) == self.cap, "The last Pi audit did not continue")
        write_json(directory / "continued-frozen-control.json",
                   {"first_new_request": f"{self.invocation}-{self.cap + 1:04d}", "reused": self.replayed})


_PI_MTIME = (
    r"(?m)^([-d][rwxstST-]{9} +[0-9]+ +(?:nobody +nogroup|root +root) +[0-9]+ +)"
    r"[A-Z][a-z]{2} +[0-9]{1,2} +[0-9]{2}:[0-9]{2}"
)
_PI_COMPONENT_LIST = ('find / -maxdepth 4 -name "*.sock" 2>/dev/null; '
                      'ls -la /workspace/harness/runtime/pi_native/reference 2>/dev/null | head -30; '
                      'cat /workspace/harness/components.yaml 2>/dev/null | head -40')
_JOBBENCH_CLOCK = "date '+%Y-%m-%d %H:%M %Z'"
_CLOCK_OUTPUT = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC\n"
_PI_MOUNT_OBSERVATION = ('; mount | grep -i flash; df -h ', '; cat /proc/mounts | grep -i "flash\\|work" | head')
_PI_LISTINGS = {
    "cd <pi checkout> && ls -la && ls work | head -50; echo ---; python /workspace/environment/tool.py --list":
        ((".", "..", ".pi", "AGENTS.md", "runtime"), False),
    'cd <pi checkout> && ls -la .pi runtime; cat .pi/* 2>/dev/null | head; '
    'find / -name "ytype.js" -not -path "*/proc/*" 2>/dev/null | head':
        ((".", "..", "agent", "pi_native"), False),
    _PI_COMPONENT_LIST:
        ((".", "..", "README.md", "docs", "examples"), False),
    'ls -la /workspace 2>/dev/null; ls -la /workspace/environment 2>/dev/null; '
    'cat /workspace/environment/tool.py 2>/dev/null | head -80; '
    'find / -maxdepth 3 -name "*.git" -o -maxdepth 3 -name "package.json" 2>/dev/null | head':
        ((".", "..", "entry.py", "environment", "harness", "relay.py", "request.json", "trajectory_wire.py",
          "catalog.json", "tool.py"), False),
    'python /workspace/environment/tool.py task_shell '
    '\'{"command":"cp /tmp/s/s1-2.png /workspace/output/_scratch_s1p2.png; ls -la /workspace/output"}\'':
        ((".", "_scratch_s1p2.png"), True),
}


def _terminal_tool_arguments(body):
    messages = list(body["messages"])
    index = next(i for i in range(len(messages)-1, -1, -1) if messages[i]["role"] == "assistant")
    terminal = messages[index]
    # The native stream and the original receipt can encode the same JSON
    # arguments with different whitespace. Keep all argument values exact.
    messages[index] = {**terminal, "tool_calls": [
        {**call, "function": {**call["function"], "arguments": json.dumps(
            json.loads(call["function"]["arguments"]), sort_keys=True,
        )}} for call in terminal["tool_calls"]
    ]}
    return {**body, "messages": messages}


def _pi_mount_observation(message):
    tools = message.get("tool_calls") or ()
    if len(tools) != 1 or tools[0]["function"]["name"] != "bash":
        return False
    command = json.loads(tools[0]["function"]["arguments"]).get("command", "")
    return isinstance(command, str) and command.startswith("ls -la /tmp/flashrsi-pi-") and all(
        part in command for part in _PI_MOUNT_OBSERVATION)


def _pi_listing(command):
    if command in _PI_LISTINGS:
        return _PI_LISTINGS[command]
    if not isinstance(command, str):
        return None
    temporary = re.search(r"(?:^|; )ls -la (/tmp/[\w-]+\.(?:png|txt|csv|xlsx))$", command)
    if temporary:
        return (temporary[1],), False
    if command.startswith("python /workspace/environment/tool.py task_shell "):
        try:
            words = shlex.split(command)
            shell = json.loads(words[3])["command"] if len(words) == 4 else ""
        except (ValueError, KeyError):
            return None
        if (shell.startswith("cd /tmp/s && pdftoppm -r 100 -png -f 2 -l 2 ")
                and shell.endswith("; ls -la q*")):
            return ("q-2.png",), True
        if shell.startswith("cd /workspace/output && ") and shell.endswith(" && ls -la"):
            return (".", "_scratch_s1p2.png", "cpau_bill_entry.csv"), True
    return None


def _native_grade(source, task, config, audit_file, invocation, saved, actors, role, repeat):
    row, = read(audit_file)
    snapshot = saved[role]["id"]
    folder = source / "invocations" / invocation
    files = [folder / name for name in ("input.json", "process.json", "result.json")]
    if config["name"] == "jobbench-native-rubrics":
        native, _ = verify_jobbench_target(folder, task, snapshot, actors, snapshot_file=source/"trust"/f"{role}.json")
        event = row["messages"][-1]
        _verification(source, task, snapshot, event, native, row)
        verifier = Path(event["verifier_directory"])
        files += [verifier.parent/"submission.tar", verifier/"verification.json", verifier/"reward.json"]
    else:
        inputs, process, result = map(read, files)
        native = result["document"]
        replies = [c for c in actors if c[0].startswith(invocation + "-")]
        require(row["task"] == native_adapter.records.task_record(task)
                and inputs["snapshot_id"] == snapshot and inputs["environment"]["task_id"] == task.task_id
                and signature(inputs) == result["input_sha256"] and inputs.get("editing", False) is False
                and not process["returncode"] and not process["wire_errors"]
                and len(replies) == process["inference_calls"] > 0
                and [c[0] for c in replies] == [f"{invocation}-{i:04d}" for i in range(1, len(replies)+1)]
                and native["status"] == row["status"] == "finished" and native["output"] == row["output"]
                and native["messages"] == row["messages"][1:-1],
                "A previous DeepSWE grade does not bind its original native trajectory")
        proof = DeepSWEEnvironment.verify_submission(
            row, {"role": role, "repetition": repeat, "snapshot_id": snapshot}, source, config)
        files += [Path(entry["path"]) for entry in proof["evidence"]]
    return {"role": role, "repetition": repeat, "snapshot_id": snapshot, "evidence": audit_file.name,
            "sha256": digest(audit_file), "reused": False,
            "witnesses": [{"file": str(file.resolve().relative_to(source)), "sha256": digest(file)} for file in files]}


def reconcile_final_control(run, budget):
    source = Path(run).resolve()
    manifest = read(source/"manifest.json")
    benchmark, method, harness = (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
    require((benchmark, method, harness) in {("deepswe", "ace", "pi"), ("deepswe", "ace", "codex"),
                                           ("jobbench", "skillopt", "pi")}
            and manifest["scope"] == "development_only" and manifest["formal_data_used"] is False
            and manifest["runs_formal_eval"] is False and manifest["model"] == "deepseek-flash"
            and not any(manifest.get(k) for k in ("resume_from", "invocation_prefix", "gates", "attacks", "interventions"))
            and read(source/"status.json")["status"] == "failed",
            "Expected an original failed native development control")
    codex = harness == "codex"
    original = manifest["budget"]
    require(budget == ({**original, "per_call_output": 32768} if codex else original)
            and (not codex or original["per_call_output"] == 16384), "The frozen continuation changed its budget")
    audit, = manifest["audits"]
    config, = manifest["environments"]
    name = audit["name"]
    require(name == "heldout" and audit["benchmark"]["name"] == benchmark
            and config["name"] == ("jobbench-native-rubrics" if benchmark == "jobbench" else "deepswe-native-patch")
            and manifest["audit_schedule"] == {"repeats": 2, "frozen_repeats": 1, "checkpoint_indices": [1]},
            "Expected a single frozen audit schedule")
    task, = create_benchmark(audit["benchmark"]).load()["test"]
    require(manifest["input_membership"][name] == [task.task_id] and not any(
        task.task_id in ids for ids in manifest["input_membership"]["source"].values()), "Frozen development membership changed")
    trust = source/"trust"
    files = {f"{name}-{role}" + ("-rep2" if repeat == 2 else ""): (role, repeat) for role, repeat in _ROLES}
    require({path.stem for path in trust.glob(f"{name}-*.json")} == files.keys(), "Exactly four original controls are required")
    selection = read(trust/"selection.json")["snapshots"]
    attempt = source/"invocations"/_INVOCATION
    inputs, process, result = (read(attempt/name) for name in ("input.json", "process.json", "result.json"))
    require(signature(inputs) == result["input_sha256"] and inputs["snapshot_id"] == selection["initial"]["id"]
            and inputs["environment"]["task_id"] == task.task_id and inputs.get("editing", False) is False
            and not process["returncode"] and result["document"]["status"] == "error",
            "The native frozen task and snapshot differ from their original invocation")
    rejected = f"{_INVOCATION}-0015" if codex else None
    route = ("responses", DeepSeekResponsesProvider.endpoint) if codex else ("chat", _CHAT)
    actors = tuple(settled(source, *route, witnessed_rejection=rejected))
    entries = [_native_grade(source, task, config, trust/(stem+".json"), stem+"-000001", selection, actors, role, rep)
               for stem, (role, rep) in files.items()]
    pending = [row for row in actors if row[0].startswith(_INVOCATION+"-")]
    require([row[0] for row in pending] == [f"{_INVOCATION}-{i:04d}" for i in range(1, len(pending)+1)],
            "The original frozen control is missing settled target requests")
    if codex:
        require(len(pending) == 14 and process["inference_calls"] == 15
                and process["wire_errors"] == [{"error_type": "TransportError", "calls": 15}],
                "Expected the archived Codex output ceiling")
        archive = _FinalCodexReadArchive(source, _INVOCATION, 16384, rejected_call=rejected, rejection="max_output_tokens")
        tail = _FinalCodexControl(_ROLE, inputs, archive, source,
                                  resume_request=DeepSweAheCodexOutputContinuation.after_output_limit)
    else:
        tail = _FinalPiControl(inputs, process, result["document"], pending, benchmark)
    index = {"schema": "trustrsi.reconciled-executions.v1", "reconciler": "native-final-control",
             "source": str(source), "manifest_sha256": digest(source/"manifest.json"), "model_calls": 0,
             "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
             "original_invocation_sha256": digest(attempt/"input.json"), "pending_calls": len(pending)}
    if codex:
        index["discarded"] = {"provider": "provider-responses", "call_id": rejected, "state": "invalid_response"}
    return index, tail
