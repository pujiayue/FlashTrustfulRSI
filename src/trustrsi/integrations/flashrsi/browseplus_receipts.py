"""Recover independently graded BrowseComp-Plus holdouts from a sealed interruption."""

from collections import Counter
import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .browseplus import SEARCH_LIMIT, load_judge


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
