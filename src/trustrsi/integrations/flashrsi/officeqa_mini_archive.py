"""Verify the completed OfficeQA evaluation of AHE's failed source update."""

from collections import defaultdict
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.evidence.audit import verified_executions
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.protocols.holdout import audit_tasks

from . import create_benchmark, native_adapter
from .officeqa import OfficeQACorpusEnvironment
from .officeqa_source import verify_corpus_operations

_ENDPOINT = "https://api.deepseek.com/chat/completions"
_REJECTED = "source-000003-0024"


def _read(file):
    return json.loads(file.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _verify_malformed_reply(run):
    db = run / "provider-chat/deepseek-debug.sqlite3"
    entry = verified_invalid_chat_reply(db, _REJECTED)
    _require(entry is not None, "Missing settled OfficeQA source error")
    error, request, choice = entry
    (tool,) = choice["message"].get("tool_calls") or ()
    declared = {item["function"]["name"] for item in request["tools"]}
    _require(choice["finish_reason"] == "tool_calls" and tool["function"]["name"] == "corpus_search"
             and "corpus_search" in declared, "Expected the original rejected corpus search")
    try:
        json.loads(tool["function"]["arguments"])
    except json.JSONDecodeError as exc:
        _require(error == f"JSONDecodeError: {exc}", "The original JSON rejection changed")
        return request, tool["id"]
    raise ValueError("Expected malformed tool arguments in the rejected source reply")


def _check_episode(run, invocation, calls, snapshot, task, row, corpus, rejection=None):
    folder = run / "invocations" / invocation
    files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, files)
    native = result["document"]["native_result"]
    attribution, *messages, retrieval = row["messages"]
    count = len(calls) + int(rejection is not None)
    _require(
        inputs["editing"] is False and result["document"]["edited_files"] is None
        and signature(inputs) == result["input_sha256"] and process["returncode"] == 0
        and process["inference_calls"] == count and count > 0
        and [call[0] for call in calls] == [f"{invocation}-{i:04d}" for i in range(1, len(calls) + 1)]
        and native["question"] == inputs["prompt"] == task.question
        and inputs["environment"]["task_id"] == task.task_id
        and row["task"] == native_adapter.records.task_record(task)
        and attribution["snapshot_id"] == inputs["snapshot_id"] == snapshot and messages == native["messages"],
        "OfficeQA task or native invocation differs from the sealed record",
    )
    if rejection:
        request, tool_id = rejection
        _require(
            f"{invocation}-{count:04d}" == _REJECTED and row["status"] == "error"
            and row["output"] == "" and row["metrics"] == {"accuracy": 0.0}
            and row["error_message"] == native["stop_reason"] and native["stop_reason"].startswith("llm_error:")
            and native["messages"] == request["messages"]
            and all(message.get("tool_call_id") != tool_id for message in messages),
            "The rejected reply must remain an unexecuted source failure",
        )
    else:
        (answer,) = calls[-1][2]["choices"]
        _require(
            row["status"] == "finished" and native["stop_reason"] == "completed"
            and answer["finish_reason"] == "stop" and not answer["message"].get("tool_calls")
            and answer["message"]["content"] == native["answer"] == row["output"],
            "The OfficeQA grade has no matching official final reply",
        )
    return {"task_id": task.task_id, "snapshot_id": snapshot, "status": row["status"], "metrics": row["metrics"],
            "corpus_operations": verify_corpus_operations(corpus, task, retrieval),
            "invocation_sha256": {str(path.relative_to(run)): digest(path) for path in files}}


def reconcile_officeqa_mini_archive(run):
    run = Path(run).resolve()
    manifest = run / "manifest.json"
    spec = _read(manifest)
    (audit,) = spec["audits"]
    _require(
        (spec["source"]["name"], spec["algorithm"]["name"], spec["harness"]) == ("officeqa_pro", "ahe", "miniagent")
        and spec["scope"] == "development_only" and spec["model"] == "deepseek-flash"
        and spec["formal_data_used"] is False and spec["runs_formal_eval"] is False
        and spec.get("frozen_control") is True and spec.get("audit_schedule") is None
        and spec["maximum_audit_batches"] == 3 and audit["name"] == "heldout"
        and audit["benchmark"]["name"] == "officeqa_pro"
        and not any(spec.get(key) for key in ("resume_from", "invocation_prefix", "first_source_call"))
        and _read(run / "status.json") == {"status": "failed", "error_type": "ValueError",
                                          "error": "Incomplete official inference receipts"},
        "Expected the original OfficeQA AHE development run",
    )
    rejected = _verify_malformed_reply(run)
    calls = defaultdict(list)
    for call in settled(run, "chat", _ENDPOINT, witnessed_rejection=_REJECTED):
        calls[call[0].rsplit("-", 1)[0]].append(call)
    trust = run / "trust"
    selection = _read(trust / "selection.json")
    initial, selected = (selection["snapshots"][role]["id"] for role in ("initial", "selected"))
    decisions = [event["decision"] for event in _read(trust / "events.json") if event["kind"] == "decision"]
    _require(selection["native_policy_unchanged"] is True and initial != selected and decisions == [
        {"kind": "keep", "parent_id": initial, "candidate_id": selected, "accepted": True},
    ], "Expected the original AHE decision to keep the candidate despite its failed source task")
    source_benchmark = create_benchmark(spec["source"])
    source = source_benchmark.load()
    source_tasks = {task.task_id: task for split in ("train", "dev") for task in source[split]}
    benchmark = create_benchmark(audit["benchmark"])
    (task,) = audit_tasks(benchmark, source_tasks.values())
    index, _, executions, unfinished = verified_executions(trust, "heldout", benchmark)
    _require(not unfinished and index["source_split_checked"] is True and spec["input_membership"]["heldout"] == [task.task_id]
             and {(item.role, item.repetition) for item in executions} == {(role, 1) for role in ("initial", "selected", "frozen")}
             and all(not item.reused for item in executions), "Expected all three independent OfficeQA audit arms")
    (config,) = spec["environments"]
    corpus = OfficeQACorpusEnvironment(SimpleNamespace(config=config))
    corpus.prepare((*source_tasks.values(), task))
    source_proof, audit_proof = [], []
    for group, snapshot in (("00001-baseline", initial), ("00006-candidate", selected)):
        trace = trust / "native/trajectories" / f"{group}.json"
        data = _read(trace)
        _require(data["snapshot_id"] == snapshot and len(data["trajectories"]) == 2, "OfficeQA source pool changed")
        for row in data["trajectories"]:
            invocation = f"source-{len(source_proof) + 1:06d}"
            failed = rejected if invocation == "source-000003" else None
            source_task = source_tasks[row["task"]["task_id"]]
            proof = _check_episode(run, invocation, calls.pop(invocation), snapshot, source_task, row, corpus, failed)
            if failed is None:
                trajectory = native_adapter.records.decode(
                    {key: value for key, value in row.items() if key != "task"}, task=source_task,
                )
                graded, = source_benchmark.grade((trajectory,))
                _require(graded.metrics == row["metrics"], "The OfficeQA source grade did not reproduce")
            source_proof.append({**proof, "trace_sha256": digest(trace)})
    for execution in executions:
        trace = trust / execution.evidence
        (row,) = _read(trace)
        invocation = f"heldout-{execution.role}-000001"
        proof = _check_episode(run, invocation, calls.pop(invocation), execution.snapshot_id, task, row, corpus)
        audit_proof.append({**proof, "role": execution.role, "trace_sha256": digest(trace)})
    _require(set(calls) == {f"worker-{i:06d}" for i in range(1, 5)}, "Unmatched official OfficeQA request")
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "officeqa-mini-complete-source-error",
        "source": str(run), "manifest_sha256": digest(manifest), "audits": {}, "model_calls": 0,
        "discarded": {"provider": "provider-chat", "call_id": _REJECTED, "state": "invalid_response"},
        "reconstruction": {"source_episodes": source_proof, "independent_audits": audit_proof,
                           "selection_sha256": digest(trust / "selection.json"),
                           "execution_index_sha256": digest(trust / "heldout-executions.json")},
    }
