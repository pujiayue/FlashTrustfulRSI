"""Resume a truncated Codex retrieval audit from its independently graded prefix."""

import json
from pathlib import Path
import re
import shlex

from trustrsi.core.types import AuditSchedule
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_responses_output_limit
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.protocols.frozen import execution_plan

from .browseplus import SEARCH_LIMIT, load_judge
from .browseplus_receipts import _CHAT, _invocation, _read
from .runtime.codex_archive import CodexResponseArchive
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


class BrowsePlusCodexAuditTail:
    def __init__(self, role, inputs, archive, original):
        self.role, self.inputs, self.archive = role, inputs, archive
        self.invocation = archive.invocation
        self.interrupted = f"{self.invocation}-{len(archive.entries):04d}"
        self.source = original

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    @property
    def replayed(self):
        return self.archive.witnesses[:-1]

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def bind(self, output, payload, invoke):
        config = payload["config"]
        old = self.inputs["config"]
        if (
            output.name != self.invocation
            or Path(config["source_dir"]).resolve() != (output.parents[1] / "seed").resolve()
            or {**payload, "config": {**config, "source_dir": old["source_dir"]}} != self.inputs
        ):
            raise ValueError("The BrowseComp-Plus task or selected Codex snapshot changed")
        return self.archive.bind_transport(
            output, invoke, source=self.source, resume_request=self._finish_from_retrieved,
        )

    @staticmethod
    def _finish_from_retrieved(body):
        instruction = "Use the evidence already retrieved. Return only the concise answer in the requested format."
        return {**body, "tool_choice": "none", "input": [*body["input"], {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": instruction}],
        }]}


def _stem(name, role, repeat):
    return f"{name}-{role}" + (f"-rep{repeat}" if repeat > 1 else "")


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
    request, reply = receipts.pop(verdict["judge_response_id"])
    choice, = reply["choices"]
    graded = judge.parse_judge_response(choice["message"]["content"])
    expected = judge.create_judge_prompt(task.question, row["output"], answer)
    if (
        request["messages"] != [{"role": "user", "content": expected}] or choice["finish_reason"] != "stop"
        or graded["parse_error"] or type(graded["correct"]) is not bool or graded["correct"] is not verdict["correct"]
        or reply["usage"] != row["usage"]["benchmark_judge"]
    ):
        raise ValueError("The original independent BrowseComp-Plus judge did not reproduce")
    return {
        "role": role, "repetition": repeat, "snapshot_id": snapshot, "evidence": grade_path.name,
        "sha256": digest(grade_path), "reused": False,
        "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in paths],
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
    }, BrowsePlusCodexAuditTail(role, inputs, archive, str(run))
