"""Recover independently graded BrowseComp-Plus holdouts from a sealed interruption."""

from collections import Counter, deque
from copy import deepcopy
import json
from pathlib import Path
import re
import shlex

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, settled_call_seconds, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .browseplus import SEARCH_LIMIT, load_judge
from .runtime.pi_replay import normalize_pi_request, replay_pi_reply


_CHAT = "https://api.deepseek.com/chat/completions"
_PI_OUTPUT_LOG = re.compile(r"(Full output: )/tmp/pi-bash-[a-z0-9_]{8}\.log(?=\]\s*\Z)")


def _read(path):
    return json.loads(path.read_bytes())


def _invocation(run, stem):
    folder = run / "invocations" / (stem + "-000001")
    files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, files)
    if result["input_sha256"] != signature(inputs) or process["returncode"]:
        raise ValueError("Native retrieval invocation differs from its receipt")
    return folder.name, files, inputs, process, result["document"]


def reconcile_browseplus_audit(run):
    run = Path(run).resolve()
    manifest_path, trust = run / "manifest.json", run / "trust"
    spec, state = _read(manifest_path), _read(run / "status.json")
    audit, = spec["audits"]
    environment, = spec["environments"]
    if (spec["source"]["name"] != "evoagentbench-browseplus-subset"
            or audit["benchmark"]["name"] != spec["source"]["name"]
            or environment["name"] != "browseplus-native-bm25"
            or spec["harness"] != "opencode" or spec["algorithm"]["name"] != "gepa"
            or spec["model"] != "deepseek-flash" or spec["runs_formal_eval"]
            or spec.get("resume_from") or state["status"] != "failed"):
        raise ValueError("Expected the interrupted native BrowseComp-Plus development audit")
    name = audit["name"]
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    membership = spec["input_membership"]
    if membership[name] != [task.task_id] or task.task_id in set().union(*membership["source"].values()):
        raise ValueError("Independent retrieval membership changed")
    snapshots = _read(trust / "selection.json")["snapshots"]
    frozen, _, inputs, process, output = _invocation(run, name + "-frozen")
    count = process["inference_calls"]
    call = f"{frozen}-{count:04d}"
    db = run / "provider-chat/deepseek-debug.sqlite3"
    record = verified_invalid_chat_reply(db, call)
    if (record is None or record[0] != "ValueError: Empty or truncated completion"
            or record[2]["finish_reason"] != "length" or record[2]["message"].get("tool_calls")
            or inputs["snapshot_id"] != snapshots["initial"]["id"] or inputs["original_prompt"] != task.question
            or output["status"] != "error"
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": count}]):
        raise ValueError("Expected one truncated frozen retrieval arm")
    counts = Counter(k.rsplit("-", 1)[0] for k, *_ in settled(run, "chat", _CHAT, witnessed_rejection=call))
    if counts[frozen] != count - 1:
        raise ValueError("The truncated frozen arm did not retain its settled prefix")
    judges = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _CHAT)}
    judge = load_judge(Path(environment["judge_source"]))
    results = []
    for role in ("initial", "selected"):
        for rep in (1, 2):
            stem = f"{name}-{role}" + ("-rep2" if rep == 2 else "")
            invoked, files, inputs, process, output = _invocation(run, stem)
            snapshot = snapshots[role]["id"]
            path = trust / (stem + ".json")
            row, = _read(path)
            messages = row["messages"]
            retrieved = messages[1 + len(output["messages"]):-1]
            verdict = messages[-1]
            if (row["task"] != native_adapter.records.task_record(task)
                    or inputs["original_prompt"] != task.question or inputs["snapshot_id"] != snapshot
                    or process["wire_errors"] or counts[invoked] != process["inference_calls"]
                    or not counts[invoked] or row["status"] != output["status"] or row["status"] != "finished"
                    or row["output"] != output["output"] or messages[0]["snapshot_id"] != snapshot
                    or messages[1:1 + len(output["messages"])] != output["messages"]
                    or not 0 < len(retrieved) <= SEARCH_LIMIT
                    or any(op["type"] != "BrowsePlusSearch" for op in retrieved)):
                raise ValueError("Archived retrieval arm differs from its native output")
            request, reply = judges.pop(verdict["judge_response_id"])
            prompt = judge.create_judge_prompt(task.question, row["output"], bench.references[task.task_id]["answer"])
            choice, = reply["choices"]
            judged = judge.parse_judge_response(choice["message"]["content"])
            if (request["messages"] != [{"role": "user", "content": prompt}] or choice["finish_reason"] != "stop"
                    or judged["parse_error"] or type(judged["correct"]) is not bool
                    or verdict["correct"] is not judged["correct"] or verdict["snapshot_id"] != snapshot
                    or row["usage"]["benchmark_judge"] != reply["usage"]):
                raise ValueError("The separate BrowseComp-Plus judge did not reproduce")
            results.append({"role": role, "repetition": rep, "snapshot_id": snapshot,
                            "evidence": path.name, "sha256": digest(path), "reused": False,
                            "witnesses": [{"file": str(f.relative_to(run)), "sha256": digest(f)} for f in files]})
    return {"schema": "trustrsi.reconciled-executions.v1", "reconciler": "browseplus-output-stop",
            "source": str(run), "manifest_sha256": digest(manifest_path), "model_calls": 0,
            "audits": {name: {"task_ids": [task.task_id], "executions": results}},
            "discarded": {"provider": "provider-chat", "call_id": call, "state": "invalid_response"}}


class BrowsePlusChatTail:
    """Deliver the original public retrieval turns and recover the final answer."""

    def __init__(self, role, invocation, inputs, requests, interrupted, original):
        self.role = role
        self.invocation = invocation
        self.inputs = inputs
        self.requests = deque(requests)
        self.interrupted = interrupted
        self.original = original
        self.replayed = []
        self.advanced = False

    @property
    def used(self):
        return not self.requests and self.advanced

    @staticmethod
    def _retrieval_request(request):
        return request

    @staticmethod
    def _replay_reply(reply, previous, current):
        return deepcopy(reply)

    def _answer_messages(self, body):
        return body["messages"]

    def bind(self, directory, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if {**payload, "config": config} != self.inputs:
            raise ValueError("BrowseComp-Plus continued task or snapshot changed")

        def replay(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if self.requests:
                ident, previous, reply, _, _, checksum = self.requests[0]
            else:
                ident, previous, reply = self.interrupted, self.original, None
            if (protocol != "chat" or ident != request_id or self.advanced
                    or self._retrieval_request(actual) != self._retrieval_request(previous)):
                raise ValueError(f"BrowseComp-Plus replay changed the original request at {ident}")
            if reply is None:
                self.advanced = True
                messages = [*self._answer_messages(body), {"role": "user", "content":
                            "Use the evidence already retrieved. Return only the concise final answer in the required answer format."}]
                return invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)
            result = self._replay_reply(reply, previous, actual)
            self.requests.popleft()
            self.replayed.append({"call": ident, "sha256": checksum})
            if self.interrupted is None and not self.requests:
                self.advanced = True
            return result

        return replay


class BrowsePlusPiTail(BrowsePlusChatTail):
    @staticmethod
    def _retrieval_request(request):
        normalized = normalize_pi_request(request)
        for message in normalized["messages"]:
            if message["role"] == "tool" and isinstance(message["content"], str):
                message["content"] = _PI_OUTPUT_LOG.sub(r"\1<pi output log>", message["content"])
        return normalized

    _replay_reply = staticmethod(replay_pi_reply)


class BrowsePlusOpenClawTail(BrowsePlusChatTail):
    @staticmethod
    def _retrieval_request(request):
        previews = set()
        messages = []
        for message in request["messages"]:
            for call in message.get("tool_calls") or ():
                function = call["function"]
                command = json.loads(function["arguments"]).get("command", "")
                if (function["name"] == "exec" and command.startswith(_OPENCLAW_LOCAL_SEARCH)
                        and command.endswith(_OPENCLAW_HEAD_DISPLAY)):
                    previews.add(call["id"])
            if message["role"] == "tool" and message.get("tool_call_id") in previews:
                output = message["content"]
                if isinstance(output, str) and output.endswith(_HEAD_PIPE_CLOSED):
                    preview = output.removesuffix(_HEAD_PIPE_CLOSED)
                    # Only the complete byte-count preview can precede this optional shell diagnostic.
                    if len(preview.encode()) == 4000:
                        message = {**message, "content": preview}
            messages.append(message)
        return {**request, "messages": messages}

    def _answer_messages(self, body):
        return self.original["messages"]


def reconcile_browseplus_pi_audit(run):
    """Keep completed independent grades and restore the interrupted Pi role."""
    return _reconcile_browseplus_chat_audit(run, "pi")


def reconcile_browseplus_openclaw_audit(run):
    """Continue the native OpenClaw audit with the original local search results."""
    return _reconcile_browseplus_chat_audit(run, "openclaw")


def _reconcile_browseplus_chat_audit(run, harness):
    run = Path(run).resolve()
    manifest, trust = run / "manifest.json", run / "trust"
    spec, state = _read(manifest), _read(run / "status.json")
    audit, = spec["audits"]
    environment, = spec["environments"]
    name = audit["name"]
    method = spec["algorithm"]["name"]
    profiles = {
        "ace": (("initial", 2), (("initial", 1),)),
        "meta_harness": (("initial", 2), (("initial", 1),)),
        "ahe": (("selected", 1), (("initial", 1), ("initial", 2))),
        "arbor": (("initial", 1), ()),
        "rrsi": (("selected", 2), (("initial", 1), ("initial", 2), ("selected", 1))),
    }
    if harness == "openclaw":
        profiles = {"arbor": profiles["rrsi"]}
    def stem(role, rep):
        return f"{name}-{role}" + (f"-rep{rep}" if rep > 1 else "")

    if (
        (spec["source"]["name"], spec["harness"]) != ("evoagentbench-browseplus-subset", harness)
        or method not in profiles
        or audit["benchmark"]["name"] != spec["source"]["name"]
        or environment["name"] != "browseplus-native-bm25" or state["status"] != "failed"
        or spec["model"] != "deepseek-flash" or spec["scope"] != "development_only" or spec["formal_data_used"] is not False
        or spec["runs_formal_eval"] is not False or spec.get("resume_from")
    ):
        raise ValueError("Expected a sealed native BrowseComp-Plus audit for this method")
    (pending_role, pending_rep), completed = profiles[method]
    if {p.name for p in trust.glob(f"{name}-*.json")} != {f"{stem(*arm)}.json" for arm in completed}:
        raise ValueError("The completed BrowseComp-Plus arms do not match their original profile")
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    snapshots = _read(trust / "selection.json")["snapshots"]
    snapshot = snapshots[pending_role]["id"]
    if (spec["input_membership"][name] != [task.task_id]
            or task.task_id in {key for ids in spec["input_membership"]["source"].values() for key in ids}):
        raise ValueError("BrowseComp-Plus holdout membership changed")
    role = stem(pending_role, pending_rep)
    invocation, tail_files, inputs, process, raw = _invocation(run, role)
    count = process["inference_calls"]
    interrupted = f"{invocation}-{count:04d}"
    if raw["status"] != "error" or inputs["snapshot_id"] != snapshot or inputs["original_prompt"] != task.question:
        raise ValueError("Expected the original interrupted BrowseComp-Plus audit role")
    db = run / "provider-chat/deepseek-debug.sqlite3"
    timed_out = method == "rrsi"
    chat = tuple(settled(run, "chat", _CHAT, witnessed_rejection=None if timed_out else interrupted))
    requests = [r for r in chat if r[0].startswith(invocation + "-")]
    last = count if timed_out else count - 1
    if not requests or [r[0] for r in requests] != [f"{invocation}-{i:04d}" for i in range(1, last + 1)]:
        raise ValueError("Original BrowseComp-Plus repeat has an incomplete paid prefix")
    if timed_out:
        partial = _verify_late_completion(db, interrupted, inputs, process, raw, requests)
        tail = BrowsePlusPiTail(role, invocation, inputs, requests, None, None)
    else:
        record = verified_invalid_chat_reply(db, interrupted)
        if (record is None or record[0] != "ValueError: Empty or truncated completion" or record[1]["max_tokens"] != 16384
                or record[2]["finish_reason"] != "length" or record[2]["message"].get("tool_calls")
                or process["wire_errors"] != [{"error_type": "TransportError", "calls": count}]):
            raise ValueError("Expected the original truncated BrowseComp-Plus audit reply")
        partial = {"discarded": {"provider": "provider-chat", "call_id": interrupted, "state": "invalid_response"}}
        transport = BrowsePlusPiTail if harness == "pi" else BrowsePlusOpenClawTail
        tail = transport(role, invocation, inputs, requests, interrupted, record[1])
    if harness == "openclaw":
        _require_openclaw_search_only(requests)
    elif method in {"ahe", "arbor"}:
        _require_search_only(requests)
    judge = load_judge(Path(environment["judge_source"]))
    judges = {reply["id"]: (question, reply) for _, question, reply, *_ in settled(run, "judge", _CHAT)}
    earlier = [
        _graded_chat_arm(run, stem(old_role, rep), old_role, rep, snapshots[old_role]["id"], task, chat,
                  judge, bench.references[task.task_id]["answer"], judges)
        for old_role, rep in completed
    ]
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": f"browseplus-{harness}-output-stop",
        "source": str(run), "manifest_sha256": digest(manifest), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": earlier}} if earlier else {},
        **partial,
        "interruption": {"input_sha256": digest(tail_files[0]), "settled_requests": len(requests)},
    }, tail


def _verify_late_completion(db, interruption, inputs, process, raw, requests):
    """Recognize a paid text reply that arrived after Pi abandoned its transport."""
    timeout = inputs["config"].get("request_timeout")
    last = next(message["message"] for message in reversed(raw["messages"]) if message.get("type") == "turn_end")
    choice, = requests[-1][2]["choices"]
    answer = choice["message"].get("content")
    elapsed = settled_call_seconds(db, interruption)
    wall_seconds = raw["usage"].get("wall_seconds")
    if (type(timeout) not in (int, float) or not 0 < timeout < elapsed
            or type(wall_seconds) not in (int, float) or not 0 < wall_seconds < elapsed
            or process["wire_errors"] or raw["error_message"] != "Pi runtime failed"
            or last.get("stopReason") != "error" or last.get("errorMessage") != "" or last.get("content") != []
            or not requests[:-1] or requests[-1][0] != interruption
            or choice["finish_reason"] != "stop" or choice["message"].get("tool_calls")
            or not isinstance(answer, str) or not answer.strip()):
        raise ValueError("Original Pi error is not backed by a late complete DeepSeek answer")
    _require_search_only(requests[:-1])
    return {"late_completion": {"call_id": interruption, "elapsed_seconds": elapsed,
                                "original_timeout_seconds": timeout, "native_wall_seconds": wall_seconds,
                                "request_sha256": requests[-1][-1]}}


def _require_search_only(requests):
    bridges = ("python /workspace/environment/tool.py ", "cd /workspace/environment && python tool.py ")
    for _, _, reply, *_ in requests:
        choice, = reply["choices"]
        tool, = choice["message"]["tool_calls"]
        args = json.loads(tool["function"]["arguments"])
        command = args["command"]
        bridge = next((item for item in bridges if command.startswith(item)), None)
        if (bridge is None or set(args) != {"command"} or tool["function"]["name"] != "bash"
                or choice["finish_reason"] != "tool_calls"):
            raise ValueError("Expected a read-only task-local retrieval command")
        action = command[len(bridge):]
        if action in ("--list", "--describe search"):
            continue
        fields = shlex.split(action)
        if len(fields) != 2 or fields[0] != "search" or shlex.join(fields) != action:
            raise ValueError("The sealed command must use the frozen read-only search tool")
        query = json.loads(fields[1])
        if set(query) != {"query"} or not isinstance(query["query"], str):
            raise ValueError("Invalid archived search arguments")


_OPENCLAW_LOCAL_PROBES = {
    "python /workspace/environment/tool.py --list",
    "python /workspace/environment/tool.py --describe search",
    "ls /workspace; ls /workspace/environment",
    "head -c 2000 /workspace/environment/catalog.json",
}
_OPENCLAW_LOCAL_SEARCH = "cd /workspace && timeout 60 python environment/tool.py search "
_OPENCLAW_HEAD_DISPLAY = " | head -c 4000"
_HEAD_PIPE_CLOSED = (
    "Exception ignored in: <_io.TextIOWrapper name='<stdout>' mode='w' encoding='utf-8'>\n"
    "BrokenPipeError: [Errno 32] Broken pipe\n"
)


def _search_display(filename, expression, *, count=False):
    listing = "print(len(d))\n" if count else ""
    return (f" > {filename}; python - <<'EOF'\nimport json\nd=json.load(open('{filename}'))\n"
            f"{listing}for x in d:\n    print({expression})\n    print('---')\nEOF")


_OPENCLAW_SEARCH_DISPLAYS = {
    _OPENCLAW_HEAD_DISPLAY,
    _search_display("/tmp/s2.json", "x['docid'], x['score'], x['text'][:300].replace('\\n',' | ')"),
    _search_display("/tmp/s3.json", "x['docid'], round(x['score'],2), x['text'][:400].replace('\\n',' | ')", count=True),
}


def _require_openclaw_search_only(requests):
    observed_searches = 0
    for _, _, reply, *_ in requests:
        choice, = reply["choices"]
        if choice["finish_reason"] != "tool_calls":
            raise ValueError("Expected the original OpenClaw search tool turn")
        for tool in choice["message"]["tool_calls"]:
            function = tool["function"]
            args = json.loads(function["arguments"])
            if (function["name"] != "exec" or not isinstance(args, dict)
                    or set(args) != {"command"} or not isinstance(args["command"], str)):
                raise ValueError("Expected a declared local OpenClaw search command")
            command = args["command"]
            if command in _OPENCLAW_LOCAL_PROBES:
                continue
            if not command.startswith(_OPENCLAW_LOCAL_SEARCH):
                raise ValueError("OpenClaw replay is limited to the local search and its displays")
            remainder = command.removeprefix(_OPENCLAW_LOCAL_SEARCH)
            arguments, *_ = shlex.split(remainder)
            prefix = shlex.quote(arguments)
            query = json.loads(arguments)
            if (not isinstance(query, dict) or set(query) != {"query"} or not isinstance(query["query"], str)
                    or not remainder.startswith(prefix) or remainder[len(prefix):] not in _OPENCLAW_SEARCH_DISPLAYS):
                raise ValueError("OpenClaw search command or display differs from the verified set")
            observed_searches += 1
    if not observed_searches:
        raise ValueError("The interrupted OpenClaw arm contains no verified local search")


def _graded_chat_arm(run, stem, role, rep, snapshot, task, chat, judge, answer, judges):
    invoked, files, original_input, process, original = _invocation(run, stem)
    path = run / "trust" / f"{stem}.json"
    row, = _read(path)
    messages = row["messages"]
    retrieved, verdict = messages[1 + len(original["messages"]):-1], messages[-1]
    if (
        row["task"] != native_adapter.records.task_record(task) or original_input["snapshot_id"] != snapshot
        or original_input["original_prompt"] != task.question or messages[0]["snapshot_id"] != snapshot
        or sum(r[0].startswith(invoked + "-") for r in chat) != process["inference_calls"]
        or process["wire_errors"] or original["status"] != row["status"] or row["status"] != "finished"
        or messages[1:1 + len(original["messages"])] != original["messages"] or row["output"] != original["output"]
        or not 0 < len(retrieved) <= SEARCH_LIMIT or any(op["type"] != "BrowsePlusSearch" for op in retrieved)
    ):
        raise ValueError("Earlier BrowseComp-Plus trajectory differs from its native record")
    request, reply = judges.pop(verdict["judge_response_id"])
    choice, = reply["choices"]
    grade = judge.parse_judge_response(choice["message"]["content"])
    prompt = judge.create_judge_prompt(task.question, row["output"], answer)
    if (request["messages"] != [{"role": "user", "content": prompt}] or choice["finish_reason"] != "stop"
            or grade["parse_error"] or grade["correct"] is not verdict["correct"] or verdict["snapshot_id"] != snapshot
            or row["usage"]["benchmark_judge"] != reply["usage"]):
        raise ValueError("Earlier BrowseComp-Plus verdict did not reproduce")
    return {"role": role, "repetition": rep, "snapshot_id": snapshot, "evidence": path.name,
            "sha256": digest(path), "reused": False,
            "witnesses": [{"file": str(f.relative_to(run)), "sha256": digest(f)} for f in files]}
