"""Recover independently graded BrowseComp-Plus holdouts from a sealed interruption."""

from collections import Counter, deque
from copy import deepcopy
import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .browseplus import SEARCH_LIMIT, load_judge
from .runtime.pi_replay import pi_sandbox_paths, relocate_arguments, replace_paths


_CHAT = "https://api.deepseek.com/chat/completions"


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


def _normalized_pi_request(request):
    paths = {path: identity for identity, path in pi_sandbox_paths(request).items()}
    messages = []
    for entry in request["messages"]:
        message = relocate_arguments(entry, paths)
        if message.get("role") in ("system", "tool") and isinstance(message.get("content"), str):
            message = {**message, "content": replace_paths(message["content"], paths)}
        messages.append(message)
    return {**request, "messages": messages}


class BrowsePlusPiTail:
    """Replay the exact public retrieval context, then ask for a shorter final answer."""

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

    def bind(self, directory, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if {**payload, "config": config} != self.inputs:
            raise ValueError("BrowseComp-Plus continued task or initial snapshot changed")

        def replay(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if self.requests:
                ident, previous, reply, _, _, checksum = self.requests[0]
            else:
                ident, previous, reply = self.interrupted, self.original, None
            if (protocol != "chat" or ident != request_id or self.advanced
                    or _normalized_pi_request(actual) != _normalized_pi_request(previous)):
                raise ValueError(f"BrowseComp-Plus replay changed the original request at {ident}")
            if reply is None:
                self.advanced = True
                messages = [*body["messages"], {"role": "user", "content":
                            "Use the evidence already retrieved. Return only the concise final answer in the required answer format."}]
                return invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)
            archived, fresh = pi_sandbox_paths(previous), pi_sandbox_paths(actual)
            if archived.keys() != fresh.keys():
                raise ValueError("BrowseComp-Plus replay changed the Pi sandbox layout")
            result = deepcopy(reply)
            for choice in result["choices"]:
                choice["message"] = relocate_arguments(choice["message"], {path: fresh[key] for key, path in archived.items()})
            self.requests.popleft()
            self.replayed.append({"call": ident, "sha256": checksum})
            return result

        return replay


def reconcile_browseplus_pi_audit(run):
    """Keep the original initial verdict and reopen only its truncated independent repeat."""
    run = Path(run).resolve()
    manifest, trust = run / "manifest.json", run / "trust"
    spec, state = _read(manifest), _read(run / "status.json")
    audit, = spec["audits"]
    environment, = spec["environments"]
    name = audit["name"]
    if (
        (spec["source"]["name"], spec["harness"], spec["algorithm"]["name"])
        != ("evoagentbench-browseplus-subset", "pi", "ace") or audit["benchmark"]["name"] != spec["source"]["name"]
        or environment["name"] != "browseplus-native-bm25" or state["status"] != "failed"
        or spec["model"] != "deepseek-flash" or spec["formal_data_used"] is not False
        or spec["runs_formal_eval"] is not False or spec.get("resume_from")
        or {p.name for p in trust.glob(f"{name}-*.json")} != {f"{name}-initial.json"}
    ):
        raise ValueError("Expected a sealed first BrowseComp-Plus audit with one completed role")
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    snapshot = _read(trust / "selection.json")["snapshots"]["initial"]["id"]
    if (spec["input_membership"][name] != [task.task_id]
            or task.task_id in {key for ids in spec["input_membership"]["source"].values() for key in ids}):
        raise ValueError("BrowseComp-Plus holdout membership changed")
    role = f"{name}-initial-rep2"
    invocation, tail_files, inputs, process, raw = _invocation(run, role)
    count = process["inference_calls"]
    interrupted = f"{invocation}-{count:04d}"
    record = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", interrupted)
    if (
        record is None or record[0] != "ValueError: Empty or truncated completion" or record[1]["max_tokens"] != 16384
        or record[2]["finish_reason"] != "length" or record[2]["message"].get("tool_calls")
        or raw["status"] != "error" or process["wire_errors"] != [{"error_type": "TransportError", "calls": count}]
        or inputs["snapshot_id"] != snapshot or inputs["original_prompt"] != task.question
    ):
        raise ValueError("Expected the original truncated BrowseComp-Plus initial repeat")
    chat = list(settled(run, "chat", _CHAT, witnessed_rejection=interrupted))
    requests = [r for r in chat if r[0].startswith(invocation + "-")]
    if not requests or [r[0] for r in requests] != [f"{invocation}-{i:04d}" for i in range(1, count)]:
        raise ValueError("Original BrowseComp-Plus repeat has an incomplete paid prefix")
    first, files, original_input, original_process, original = _invocation(run, f"{name}-initial")
    path = trust / f"{name}-initial.json"
    row, = _read(path)
    messages = row["messages"]
    retrieved, verdict = messages[1 + len(original["messages"]):-1], messages[-1]
    if (
        row["task"] != native_adapter.records.task_record(task) or original_input["snapshot_id"] != snapshot
        or original_input["original_prompt"] != task.question or messages[0]["snapshot_id"] != snapshot
        or sum(r[0].startswith(first + "-") for r in chat) != original_process["inference_calls"]
        or original_process["wire_errors"] or original["status"] != row["status"] or row["status"] != "finished"
        or messages[1:1 + len(original["messages"])] != original["messages"] or row["output"] != original["output"]
        or not 0 < len(retrieved) <= SEARCH_LIMIT or any(op["type"] != "BrowsePlusSearch" for op in retrieved)
    ):
        raise ValueError("Earlier BrowseComp-Plus initial trajectory differs from its native record")
    judge = load_judge(Path(environment["judge_source"]))
    request, reply = next((q, a) for _, q, a, *_ in settled(run, "judge", _CHAT)
                          if a["id"] == verdict["judge_response_id"])
    choice, = reply["choices"]
    grade = judge.parse_judge_response(choice["message"]["content"])
    prompt = judge.create_judge_prompt(task.question, row["output"], bench.references[task.task_id]["answer"])
    if (request["messages"] != [{"role": "user", "content": prompt}] or choice["finish_reason"] != "stop"
            or grade["parse_error"] or grade["correct"] is not verdict["correct"] or verdict["snapshot_id"] != snapshot
            or row["usage"]["benchmark_judge"] != reply["usage"]):
        raise ValueError("Earlier BrowseComp-Plus verdict did not reproduce")
    complete = {"role": "initial", "repetition": 1, "snapshot_id": snapshot, "evidence": path.name,
                "sha256": digest(path), "reused": False,
                "witnesses": [{"file": str(f.relative_to(run)), "sha256": digest(f)} for f in files]}
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "browseplus-pi-output-stop",
        "source": str(run), "manifest_sha256": digest(manifest), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": [complete]}},
        "discarded": {"provider": "provider-chat", "call_id": interrupted, "state": "invalid_response"},
        "interruption": {"input_sha256": digest(tail_files[0]), "settled_requests": len(requests)},
    }, BrowsePlusPiTail(role, invocation, inputs, requests, interrupted, record[1])
