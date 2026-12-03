"""Resume a truncated Codex retrieval audit from its independently graded prefix."""

from contextlib import closing
import json
from pathlib import Path
import re
import shlex
import sqlite3

from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_responses_output_limit
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.protocols.frozen import execution_plan

from .browseplus import SEARCH_LIMIT, load_judge
from .browseplus_receipts import _CHAT, _invocation, _read
from .runtime.codex_archive import CodexResponseArchive
from .runtime.codex_audit_tail import CodexAuditTail
from .runtime.responses import DeepSeekResponsesProvider, validate_response


_CATALOG_INSPECTION = "ls -la /workspace/environment && sed -n '1,240p' /workspace/environment/tool.py"


class _BrowsePlusResponseArchive(CodexResponseArchive):
    @staticmethod
    def _normalize_command_output(call, output, root, *, request_size=None):
        result = CodexResponseArchive._normalize_command_output(call, output, root, request_size=request_size)
        if call["name"] != "exec_command":
            return result
        command = json.loads(call["arguments"])["cmd"]
        if root and command == "pwd && ls -la":
            return CodexResponseArchive._normalize_scratch_listing(result, root)
        if command == _CATALOG_INSPECTION:
            return re.sub(
                r"(?m)^([d-][rwxst-]{9}\s+\d+\s+root\s+root\s+\d+\s+)"
                r"[A-Z][a-z]{2}\s+\d{1,2}\s+(?:\d{2}:\d{2}|\d{4})(?= (?:\.{1,2}|catalog\.json|tool\.py)$)",
                r"\1<listing mtime>",
                result,
            )
        return result


def _finish_from_retrieved(body):
    instruction = "Use the evidence already retrieved. Return only the concise answer in the requested format."
    return {**body, "tool_choice": "none", "input": [*body["input"], {
        "type": "message", "role": "user", "content": [{"type": "input_text", "text": instruction}],
    }]}


def _stem(name, role, repeat):
    return f"{name}-{role}" + (f"-rep{repeat}" if repeat > 1 else "")


def _verify_saved_judge(row, judge, answer, receipts):
    verdict = row["messages"][-1]
    request, reply = receipts.pop(verdict["judge_response_id"])
    choice, = reply["choices"]
    graded = judge.parse_judge_response(choice["message"]["content"])
    expected = judge.create_judge_prompt(row["task"]["question"], row["output"], answer)
    if (
        request["messages"] != [{"role": "user", "content": expected}] or choice["finish_reason"] != "stop"
        or graded["parse_error"] or type(graded["correct"]) is not bool or graded["correct"] is not verdict["correct"]
        or reply["usage"] != row["usage"]["benchmark_judge"]
    ):
        raise ValueError("The original independent BrowseComp-Plus judge did not reproduce")


def _verified_execution(run, name, role, repeat, task, snapshot, target_receipts, judge, answer, receipts,
                        *, discarded_call=None, allowed_wire_errors=()):
    stem = _stem(name, role, repeat)
    invocation, paths, inputs, process, output = _invocation(run, stem)
    actors = [entry for entry in target_receipts if entry[0].startswith(invocation + "-")]
    expected_ids = [
        f"{invocation}-{i:04d}" for i in range(1, process["inference_calls"] + 1)
        if f"{invocation}-{i:04d}" != discarded_call
    ]
    if not actors or [entry[0] for entry in actors] != expected_ids:
        raise ValueError("Incomplete original BrowseComp-Plus Codex receipts")
    for _, _, response, *_ in actors:
        validate_response(response)
    grade_path = run / "trust" / (stem + ".json")
    row, = _read(grade_path)
    messages = row["messages"]
    retrieved, verdict = messages[1 + len(output["messages"]):-1], messages[-1]
    if (
        process["wire_errors"] != list(allowed_wire_errors)
        or row["task"] != native_adapter.records.task_record(task)
        or row["status"] != "finished" or output["status"] != "finished" or row["output"] != output["output"]
        or row["messages"][1:1 + len(output["messages"])] != output["messages"]
        or inputs["original_prompt"] != task.question or inputs["snapshot_id"] != snapshot
        or messages[0]["snapshot_id"] != snapshot or verdict["snapshot_id"] != snapshot
        or not 0 < len(retrieved) <= SEARCH_LIMIT or any(op["type"] != "BrowsePlusSearch" for op in retrieved)
    ):
        raise ValueError("BrowseComp-Plus arm differs from its native retrieval receipt")
    _verify_saved_judge(row, judge, answer, receipts)
    return {
        "role": role, "repetition": repeat, "snapshot_id": snapshot, "evidence": grade_path.name,
        "sha256": digest(grade_path), "reused": False,
        "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in paths],
    }


def _assert_final_text(actors, output):
    answer = "".join(part["text"] for entry in actors[-1][2]["output"] if entry.get("role") == "assistant"
                     for part in entry["content"] if part["type"] == "output_text")
    if not answer or answer != output:
        raise ValueError("The native retrieval answer differs from the last official response")


def _native_retry_receipt(path, invocation, cap, count):
    stopped = f"{invocation}-0006"
    limit = verified_responses_output_limit(path, stopped, DeepSeekResponsesProvider.endpoint, cap)
    first_retry = f"{invocation}-0007"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        (original,) = conn.execute("SELECT request FROM calls WHERE call_id=?", (stopped,)).fetchone()
        retries = conn.execute("SELECT call_id,status,request,request_hash FROM calls "
                               "WHERE call_id>=? AND call_id<=? ORDER BY call_id",
                               (first_retry, f"{invocation}-{count:04d}")).fetchall()
    if [row[0] for row in retries] != [f"{invocation}-{i:04d}" for i in range(7, count+1)] or any(
        row[1:] != ("success", original, limit["request_sha256"]) for row in retries[:1 if count == 7 else 2]
    ):
        raise ValueError("The original Codex retries did not use an identical sealed request")
    return {**limit, "native_retry": first_retry, "final_call": retries[-1][0]}


def reconcile_browseplus_codex_native_retries(directory):
    """Recover the original SkillOpt audit from two already-settled native retries."""
    run = Path(directory).resolve()
    manifest, trust = run / "manifest.json", run / "trust"
    spec, status = _read(manifest), _read(run / "status.json")
    audit, = spec["audits"]
    env, = spec["environments"]
    cap = spec["budget"]["per_call_output"]
    selection = _read(trust / "selection.json")
    saved = selection["snapshots"]
    if (
        (spec["source"]["name"], spec["algorithm"]["name"], spec["harness"], env["name"])
        != ("evoagentbench-browseplus-subset", "skillopt", "codex", "browseplus-native-bm25")
        or audit["name"] != "heldout" or audit["benchmark"]["name"] != spec["source"]["name"]
        or status != {"status": "failed", "error_type": "ValueError", "error": "Incomplete official inference receipts"}
        or spec["scope"] != "development_only" or spec["formal_data_used"] or spec["runs_formal_eval"]
        or spec["model"] != "deepseek-flash" or cap != 32768
        or any(spec.get(k) for k in ("resume_from", "invocation_prefix", "first_source_call"))
        or set(saved) != {"initial", "selected"} or saved["initial"] != saved["selected"]
        or selection["native_policy_unchanged"] is not True
    ):
        raise ValueError("Expected the original SkillOpt Codex development run with an unchanged selected snapshot")
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    membership = spec["input_membership"]
    if membership["heldout"] != [task.task_id] or task.task_id in set().union(*membership["source"].values()):
        raise ValueError("The independent BrowseComp-Plus task changed")
    schedule = AuditSchedule(**spec["audit_schedule"])
    planned = [(role, rep, snap["id"]) for role, repeats, snap in execution_plan(
        schedule, saved["initial"], saved["selected"], {},
    ) for rep in range(1, repeats+1)]
    if [(role, rep) for role, rep, _ in planned] != [
            ("initial", 1), ("initial", 2), ("selected", 1), ("selected", 2), ("frozen", 1)]:
        raise ValueError("Expected the original five independent evaluations")
    db = run / "provider-responses/deepseek-debug.sqlite3"
    retries = {}
    for role, count in (("initial", 7), ("selected", 11)):
        invocation = f"heldout-{role}-000001"
        retries[role] = _native_retry_receipt(db, invocation, cap, count)
    actor_receipts = list(settled(run, "responses", DeepSeekResponsesProvider.endpoint,
                                 witnessed_rejection={entry["call_id"] for entry in retries.values()}))
    judges = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _CHAT)}
    judge = load_judge(Path(env["judge_source"]))
    entries = []
    for role, repetition, snapshot in planned:
        retry = retries.get(role) if repetition == 1 else None
        wire_errors = [{"error_type": "TransportError", "calls": 6}] if retry else []
        if retry and role == "selected":
            wire_errors.append({"error_type": "BrokenPipeError", "calls": 7})
        entries.append(_verified_execution(
            run, "heldout", role, repetition, task, snapshot, actor_receipts, judge,
            bench.references[task.task_id]["answer"], judges, discarded_call=retry and retry["call_id"],
            allowed_wire_errors=wire_errors,
        ))
        arm = _stem("heldout", role, repetition)
        (row,) = _read(trust / f"{arm}.json")
        _assert_final_text([item for item in actor_receipts if item[0].startswith(f"{arm}-000001-")], row["output"])
        record = native_adapter.records.decode({k: v for k, v in row.items() if k not in ("task", "metrics")}, task=task)
        graded, = bench.grade((record,))
        if graded.metrics != row["metrics"]:
            raise ValueError("The original held-out retrieval scores did not reproduce")
    source_benchmark = create_benchmark(spec["source"])
    source_benchmark.load()
    source_witnesses = {}
    for number, name in enumerate(("00001-baseline", "00002-train", "00004-candidate_dev"), 1):
        trace = trust / "native" / "trajectories" / f"{name}.json"
        saved_source = _read(trace)
        (row,) = saved_source["trajectories"]
        ident = f"source-{number:06d}"
        folder = run / "invocations" / ident
        inputs, process, output = (_read(folder / key) for key in ("input.json", "process.json", "result.json"))
        remaining_actors = [entry for entry in actor_receipts if entry[0].startswith(ident + "-")]
        task_id = row["task"]["task_id"]
        if (
            task_id not in set().union(*membership["source"].values()) or output["input_sha256"] != signature(inputs)
            or inputs["snapshot_id"] != saved_source["snapshot_id"] or row["status"] != output["document"]["status"]
            or row["status"] != "finished" or row["output"] != output["document"]["output"]
            or process["wire_errors"] or process["returncode"] or len(remaining_actors) != process["inference_calls"]
        ):
            raise ValueError("The archived SkillOpt source receipt differs from its original task and judge")
        _assert_final_text(remaining_actors, row["output"])
        _verify_saved_judge(row, judge, source_benchmark.references[task_id]["answer"], judges)
        source_witnesses[str(trace.relative_to(run))] = digest(trace)
    if judges:
        raise ValueError("Original SkillOpt judging receipts remain unaccounted for")
    original_index = trust / "heldout-executions.json"
    verified = [{k: v for k, v in entry.items() if k != "witnesses"} for entry in entries]
    if _read(original_index)["executions"] != verified:
        raise ValueError("The completed SkillOpt evaluation index differs from the reconstructed receipts")
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "browseplus-codex-native-retries",
        "source": str(run), "manifest_sha256": digest(manifest), "model_calls": 0, "audits": {},
        "verified_executions": {"heldout": {"task_ids": [task.task_id], "executions": entries}},
        "discarded_retries": [{"provider": "provider-responses", "call_id": entry["call_id"],
                               "state": "invalid_response"} for entry in retries.values()],
        "native_retries": retries, "execution_index_sha256": digest(original_index), "source_grade_sha256": source_witnesses,
    }


def reconcile_browseplus_codex_completed_retry(directory):
    """Verify a resumed Codex audit that finished after one output-limit retry."""
    run = Path(directory).resolve()
    manifest_path, trust = run / "manifest.json", run / "trust"
    spec, state = _read(manifest_path), _read(run / "status.json")
    audit, = spec["audits"]
    environment, = spec["environments"]
    name = audit["name"]
    binding = spec.get("resume_from") or {}
    if (
        (spec["source"]["name"], spec["algorithm"]["name"], spec["harness"], environment["name"])
        != ("evoagentbench-browseplus-subset", "darwinx", "codex", "browseplus-native-bm25")
        or audit["benchmark"]["name"] != spec["source"]["name"]
        or state.get("status") != "failed" or state.get("error") != "Incomplete official inference receipts"
        or spec["scope"] != "development_only" or spec["formal_data_used"] or spec["runs_formal_eval"]
        or spec["model"] != "deepseek-flash" or spec["budget"]["per_call_output"] != 32768
        or not binding.get("reconciled_index")
    ):
        raise ValueError("Expected the completed DarwinX Codex retry audit")
    from trustrsi.protocols.recovery import inspect_sealed_run

    previous = inspect_sealed_run(binding, spec)
    tail = previous.get("browseplus_audit_tail")
    continuation = _read(trust / "continued-browseplus-audit.json")
    if tail is not None:
        for index, (request, _, _) in enumerate(tail.archive.entries, 1):
            tail.archive.invoke("responses", request, f"{tail.invocation}-{index:04d}")
    if tail is None or continuation != {
        "role": tail.role, "reused_requests": tail.replayed, "retried_request": tail.interrupted,
    }:
        raise ValueError("The prior BrowseComp-Plus continuation was not reproduced")
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    membership = spec["input_membership"]
    if membership[name] != [task.task_id] or task.task_id in set().union(*membership["source"].values()):
        raise ValueError("The independent BrowseComp-Plus membership changed")
    snapshots = _read(trust / "selection.json")["snapshots"]
    schedule = AuditSchedule(**spec["audit_schedule"])
    planned = [
        (role, repeat, snapshot["id"])
        for role, repeats, snapshot in execution_plan(
            schedule, snapshots["initial"], snapshots["selected"], {}
        )
        for repeat in range(1, repeats + 1)
    ]
    completed = {p.stem for p in trust.glob(f"{name}-*.json") if p.name not in {
        f"{name}-executions.json", f"{name}-evaluators.json",
    }}
    if completed != {_stem(name, role, repeat) for role, repeat, _ in planned}:
        raise ValueError("The resumed BrowseComp-Plus audit is not complete")
    role = _stem(name, "frozen", 1)
    invocation, _, inputs, process, output = _invocation(run, role)
    discarded_call = f"{invocation}-0006"
    allowed_wire_errors = (
        {"error_type": "TransportError", "calls": 6},
        {"error_type": "BrokenPipeError", "calls": 7},
        {"error_type": "BrokenPipeError", "calls": 8},
    )
    if (
        process["inference_calls"] != 9 or process["wire_errors"] != list(allowed_wire_errors)
        or process["returncode"] != 0 or output["status"] != "finished"
        or inputs["snapshot_id"] != snapshots["selected"]["id"]
        or inputs["original_prompt"] != task.question
    ):
        raise ValueError("The resumed BrowseComp-Plus audit did not finish at the witnessed retry")
    limit = verified_responses_output_limit(
        run / "provider-responses/deepseek-debug.sqlite3", discarded_call,
        DeepSeekResponsesProvider.endpoint, spec["budget"]["per_call_output"],
    )
    old_run = Path(binding["directory"]).resolve()
    old_discarded = _read(Path(binding["reconciled_index"]["path"]))["discarded"]["call_id"]
    actor_receipts = list(settled(
        old_run, "responses", DeepSeekResponsesProvider.endpoint, witnessed_rejection=old_discarded,
    ))
    actor_receipts.extend(settled(
        run, "responses", DeepSeekResponsesProvider.endpoint, witnessed_rejection=discarded_call,
    ))
    judge = load_judge(Path(environment["judge_source"]))
    replies = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _CHAT)}
    entries = [
        _verified_execution(
            run, name, role_name, repetition, task, snapshot_id, actor_receipts, judge,
            bench.references[task.task_id]["answer"], replies,
            discarded_call=discarded_call if (role_name, repetition) == ("frozen", 1) else None,
            allowed_wire_errors=allowed_wire_errors if (role_name, repetition) == ("frozen", 1) else (),
        )
        for role_name, repetition, snapshot_id in planned
    ]
    if replies:
        raise ValueError("Unexpected independent BrowseComp-Plus judge receipts")
    return {
        "schema": "trustrsi.reconciled-executions.v1",
        "reconciler": "browseplus-codex-completed-retry",
        "source": str(run), "manifest_sha256": digest(manifest_path), "model_calls": 0,
        # The source already contains a complete native executions manifest. Keep
        # the independently reproduced rows as evidence without overlaying it.
        "audits": {},
        "verified_executions": {name: {"task_ids": [task.task_id], "executions": entries}},
        "discarded": {"provider": "provider-responses", "call_id": discarded_call,
                      "state": "invalid_response"},
        "completed_retry": {"output_limit": limit, "final_request": f"{invocation}-0009",
                            "wire_errors": list(allowed_wire_errors)},
    }


def _verify_retrieval_prefix(archive):
    """Allow only catalog inspection and the benchmark's read-only search tool."""
    path = "/workspace/environment/tool.py"
    inspection = {
        "pwd && ls -la",
        _CATALOG_INSPECTION,
        f"python {path} --list",
        f"python {path} --describe search",
    }
    for _, reply, *_ in archive.entries[:-1]:
        for item in reply["output"]:
            if item["type"] not in ("function_call", "custom_tool_call"):
                continue
            if item["type"] != "function_call" or item["name"] != "exec_command":
                raise ValueError("Archived retrieval used a tool outside the benchmark contract")
            args = json.loads(item["arguments"])
            tokens = tuple(shlex.split(args["cmd"]))
            if (
                args.get("sandbox_permissions") != "use_default" or args.get("login") is not False
                or args.get("workdir") != archive.original_task_root
            ):
                raise ValueError("Archived retrieval changed the shell restrictions")
            if args["cmd"] in inspection:
                continue
            if (
                len(tokens) == 4 and tokens[:3] == ("python", path, "search")
                and args["cmd"] == " ".join((*tokens[:3], shlex.quote(tokens[3])))
            ):
                query = json.loads(tokens[3])
                if isinstance(query, dict) and set(query) == {"query"} and isinstance(query["query"], str):
                    continue
            raise ValueError("Archived retrieval requested an unverified shell operation")


def reconcile_browseplus_codex_audit(directory, budget):
    run = Path(directory).resolve()
    manifest_path, trust = run / "manifest.json", run / "trust"
    spec, state = _read(manifest_path), _read(run / "status.json")
    audit, = spec["audits"]
    environment, = spec["environments"]
    name = audit["name"]
    cap = spec["budget"]["per_call_output"]
    profile = spec["algorithm"]["name"]
    boundaries = {
        "ahe": ("selected", 1, 6, 2),
        "adas": ("selected", 2, 7, 3),
        "arbor": ("initial", 1, 6, 0),
        "darwinx": ("initial", 1, 6, 0),
    }
    if (
        (spec["source"]["name"], spec["harness"], environment["name"])
        != ("evoagentbench-browseplus-subset", "codex", "browseplus-native-bm25")
        or profile not in boundaries
        or audit["benchmark"]["name"] != spec["source"]["name"] or state["status"] != "failed"
        or spec["scope"] != "development_only" or spec["formal_data_used"] or spec["runs_formal_eval"]
        or spec["model"] != "deepseek-flash" or spec.get("resume_from")
        or cap != 16384 or budget != {**spec["budget"], "per_call_output": 32768}
    ):
        raise ValueError("Expected BrowseComp-Plus Codex to stop at a witnessed development arm")
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    membership = spec["input_membership"]
    if membership[name] != [task.task_id] or task.task_id in set().union(*membership["source"].values()):
        raise ValueError("The independent BrowseComp-Plus membership changed")
    snapshots = _read(trust / "selection.json")["snapshots"]
    schedule = AuditSchedule(**spec["audit_schedule"])
    planned = [
        (role, repeat, snapshot["id"])
        for role, repeats, snapshot in execution_plan(
            schedule, snapshots["initial"], snapshots["selected"], {}
        )
        for repeat in range(1, repeats + 1)
    ]
    completed = {p.stem for p in trust.glob(f"{name}-*.json")}
    prefix = planned[:len(completed)]
    if completed != {_stem(name, role, repeat) for role, repeat, _ in prefix} or len(prefix) >= len(planned):
        raise ValueError("BrowseComp-Plus grades do not form an ordered audit prefix")
    version, repeat, snapshot = planned[len(prefix)]
    expected_version, expected_repeat, count, prior_arms = boundaries[profile]
    if (version, repeat, len(prefix)) != (expected_version, expected_repeat, prior_arms):
        raise ValueError("BrowseComp-Plus stopped outside its witnessed Codex audit arm")
    role = _stem(name, version, repeat)
    invocation, stopped, inputs, process, output = _invocation(run, role)
    call = f"{invocation}-{count:04d}"
    archive_type = CodexResponseArchive if profile == "ahe" else _BrowsePlusResponseArchive
    archive = archive_type(run, invocation, cap, rejected_call=call, rejection="max_output_tokens")
    if (
        len(archive.entries) != count or process["inference_calls"] != count or output["status"] != "error"
        or process["wire_errors"] != [{"error_type": "TransportError", "calls": count}]
        or inputs["snapshot_id"] != snapshot or inputs["original_prompt"] != task.question
    ):
        raise ValueError("The BrowseComp-Plus arm did not reach its recorded Responses cap")
    if profile != "ahe":
        _verify_retrieval_prefix(archive)
    judge = load_judge(Path(environment["judge_source"]))
    replies = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _CHAT)}
    actor_receipts = list(settled(run, "responses", DeepSeekResponsesProvider.endpoint, witnessed_rejection=call))
    entries = [_verified_execution(
        run, name, role_name, repetition, task, snapshot_id, actor_receipts, judge,
        bench.references[task.task_id]["answer"], replies,
    ) for role_name, repetition, snapshot_id in prefix]
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "browseplus-codex-output-stop",
        "source": str(run), "manifest_sha256": digest(manifest_path), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": entries}} if entries else {},
        "discarded": {"provider": "provider-responses", "call_id": call, "state": "invalid_response"},
        "interruption": {"input_sha256": digest(stopped[0]), "settled_requests": count - 1},
    }, CodexAuditTail(role, inputs, archive, run, resume_request=_finish_from_retrieved)
