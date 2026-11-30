"""Resume the truncated Codex retrieval audit without repeating its two initial grades."""

from pathlib import Path

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

from .browseplus import SEARCH_LIMIT, load_judge
from .browseplus_receipts import _CHAT, _invocation, _read
from .runtime.codex_archive import CodexResponseArchive
from .runtime.responses import DeepSeekResponsesProvider, validate_response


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


def _verified_initial(run, name, repeat, task, snapshot, target_receipts, judge, answer, receipts):
    stem = f"{name}-initial" + ("-rep2" if repeat == 2 else "")
    invocation, paths, inputs, process, output = _invocation(run, stem)
    actors = [entry for entry in target_receipts if entry[0].startswith(invocation + "-")]
    expected_ids = [f"{invocation}-{i:04d}" for i in range(1, process["inference_calls"] + 1)]
    if not actors or [entry[0] for entry in actors] != expected_ids:
        raise ValueError("Incomplete original BrowseComp-Plus Codex receipts")
    for _, _, response, *_ in actors:
        validate_response(response)
    grade_path = run / "trust" / (stem + ".json")
    row, = _read(grade_path)
    messages = row["messages"]
    retrieved, verdict = messages[1 + len(output["messages"]):-1], messages[-1]
    if (
        process["wire_errors"]
        or row["task"] != native_adapter.records.task_record(task)
        or row["status"] != "finished" or output["status"] != "finished" or row["output"] != output["output"]
        or row["messages"][1:1 + len(output["messages"])] != output["messages"]
        or inputs["original_prompt"] != task.question or inputs["snapshot_id"] != snapshot
        or messages[0]["snapshot_id"] != snapshot or verdict["snapshot_id"] != snapshot
        or not 0 < len(retrieved) <= SEARCH_LIMIT or any(op["type"] != "BrowsePlusSearch" for op in retrieved)
    ):
        raise ValueError("BrowseComp-Plus initial arm differs from its native retrieval receipt")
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
        "role": "initial", "repetition": repeat, "snapshot_id": snapshot, "evidence": grade_path.name,
        "sha256": digest(grade_path), "reused": False,
        "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in paths],
    }


def reconcile_browseplus_codex_audit(directory, budget):
    run = Path(directory).resolve()
    manifest_path, trust = run / "manifest.json", run / "trust"
    spec, state = _read(manifest_path), _read(run / "status.json")
    audit, = spec["audits"]
    environment, = spec["environments"]
    name = audit["name"]
    cap = spec["budget"]["per_call_output"]
    if (
        (spec["source"]["name"], spec["algorithm"]["name"], spec["harness"], environment["name"])
        != ("evoagentbench-browseplus-subset", "ahe", "codex", "browseplus-native-bm25")
        or audit["benchmark"]["name"] != spec["source"]["name"] or state["status"] != "failed"
        or spec["scope"] != "development_only" or spec["formal_data_used"] or spec["runs_formal_eval"]
        or spec["model"] != "deepseek-flash" or spec.get("resume_from")
        or cap != 16384 or budget != {**spec["budget"], "per_call_output": 32768}
        or {p.stem for p in trust.glob(f"{name}-*.json")} != {f"{name}-initial", f"{name}-initial-rep2"}
    ):
        raise ValueError("Expected BrowseComp-Plus Codex to stop at the selected development arm")
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    membership = spec["input_membership"]
    if membership[name] != [task.task_id] or task.task_id in set().union(*membership["source"].values()):
        raise ValueError("The independent BrowseComp-Plus membership changed")
    snapshots = _read(trust / "selection.json")["snapshots"]
    role = f"{name}-selected"
    invocation, stopped, inputs, process, output = _invocation(run, role)
    call = f"{invocation}-0006"
    archive = CodexResponseArchive(run, invocation, cap, rejected_call=call, rejection="max_output_tokens")
    if (
        len(archive.entries) != 6 or process["inference_calls"] != 6 or output["status"] != "error"
        or process["wire_errors"] != [{"error_type": "TransportError", "calls": 6}]
        or inputs["snapshot_id"] != snapshots["selected"]["id"] or inputs["original_prompt"] != task.question
    ):
        raise ValueError("The selected BrowseComp-Plus arm did not reach its recorded Responses cap")
    judge = load_judge(Path(environment["judge_source"]))
    replies = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _CHAT)}
    actor_receipts = list(settled(run, "responses", DeepSeekResponsesProvider.endpoint, witnessed_rejection=call))
    entries = [_verified_initial(
        run, name, repeat, task, snapshots["initial"]["id"], actor_receipts, judge,
        bench.references[task.task_id]["answer"], replies,
    ) for repeat in (1, 2)]
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "browseplus-codex-output-stop",
        "source": str(run), "manifest_sha256": digest(manifest_path), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
        "discarded": {"provider": "provider-responses", "call_id": call, "state": "invalid_response"},
        "interruption": {"input_sha256": digest(stopped[0]), "settled_requests": 5},
    }, BrowsePlusCodexAuditTail(role, inputs, archive, str(run))
