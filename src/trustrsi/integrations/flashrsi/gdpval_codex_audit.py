"""Reconcile the graded Word submissions and the first rejected selected audit turn."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .gdpval import GDPValWordEnvironment
from .gdpval_codex_source import GDPValCodexOutputContinuation, _WordResponseArchive
from .gdpval_receipts import _invocation, verified_word_execution
from .runtime.responses import DeepSeekResponsesProvider, validate_response


def _read(path):
    return json.loads(path.read_bytes())


def _verified_source_retry(run):
    """Keep the observed native retry and the original unresolved billing state."""
    original, successor = "source-000002-0013", "source-000002-0014"
    endpoint = DeepSeekResponsesProvider.endpoint
    ledger = run / "provider-responses" / "deepseek-debug.sqlite3"
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
        (setting,) = db.execute("SELECT value FROM settings").fetchone()
        rows = db.execute(
            "SELECT call_id,status,request,request_hash,response,error FROM calls "
            "WHERE call_id IN (?,?) ORDER BY call_id", (original, successor),
        ).fetchall()
    old, accepted = rows
    directory = run / "invocations" / "source-000002"
    inputs, process, result = (_read(directory / key) for key in ("input.json", "process.json", "result.json"))
    provider = json.loads(setting)
    if (
        provider["endpoint"] != endpoint or provider["model"] != "deepseek-flash"
        or old[:2] != (original, "transport_unknown") or old[4] is not None or old[5] != "TimeoutError"
        or accepted[:2] != (successor, "success") or old[2:4] != accepted[2:4]
        or sha256((endpoint + "\0" + old[2]).encode()).hexdigest() != old[3]
        or json.loads(old[2])["model"] != "deepseek-flash"
        or process["returncode"] or process["wire_errors"] != [{"error_type": "AmbiguousRequest", "calls": 13}]
        or signature(inputs) != result["input_sha256"] or result["document"]["status"] != "finished"
    ):
        raise ValueError("Source timeout is not followed by the same observed native request")
    validate_response(json.loads(accepted[4]))
    return {"original": {"provider": "provider-responses", "call_id": original, "state": "transport_unknown"},
            "accepted_call": successor, "request_sha256": old[3], "billing": "unknown",
            "native_result_sha256": digest(directory / "result.json")}


def _verify_skillopt_source(run, binding):
    """Authenticate the seven historical replies and their replacement answer."""
    source = Path(binding["directory"]).resolve()
    if (source == run or not binding.get("gdpval_skillopt_codex_output_limit")
            or digest(source / "manifest.json") != binding["manifest_sha256"]):
        raise ValueError("GDPVal SkillOpt lost its original source interruption")
    invocation = "source-000001"
    archived = _WordResponseArchive(source, invocation, 16384, rejected_call=f"{invocation}-0008",
                                   rejection="max_output_tokens")
    folder = run / "invocations" / invocation
    (replacement,) = [row for row in settled(run, "responses", DeepSeekResponsesProvider.endpoint,
                                               witnessed_rejection="heldout-selected-000001-0006")
                      if row[0].startswith(invocation + "-")]
    if (len(archived.entries) != 8 or replacement[0] != f"{invocation}-0008"
            or replacement[1]["tool_choice"] != "none" or replacement[1]["max_output_tokens"] != 32768):
        raise ValueError("GDPVal SkillOpt source answer does not match its sealed boundary")
    for index, (_, _, checksum) in enumerate(archived.entries, 1):
        witness = _read(folder / f"{invocation}-{index:04d}-archived.json")
        if (witness["source"] != str(source) or witness["stored_request_sha256"] != checksum
                or witness["reused_model_reply"] != (index < 8)
                or witness["expected_normalized_sha256"] != witness["observed_normalized_sha256"]):
            raise ValueError("GDPVal SkillOpt changed a historical source observation")


class GDPValCodexAuditTail:
    def __init__(self, role, inputs, archive, proof):
        self.role, self.inputs, self.archive, self.proof = role, inputs, archive, proof
        self.invocation = archive.invocation

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def bind(self, output, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if output.name != self.invocation or {**payload, "config": config} != self.inputs:
            raise ValueError("The GDPVal Codex audit changed its sealed task or snapshot")
        return self.archive.bind_transport(output, invoke, resume_request=GDPValCodexOutputContinuation._final_text)

    def verify(self, directory):
        if not self.used:
            raise ValueError("GDPVal Codex did not resume its rejected audit turn")
        write_json(directory / "continued-gdpval-audit.json", self.proof)


def reconcile_gdpval_codex_audit(run):
    run = Path(run).resolve()
    trust = run / "trust"
    manifest, state = (_read(run / key) for key in ("manifest.json", "status.json"))
    (audit,), (config,) = manifest["audits"], manifest["environments"]
    name, cap = audit["name"], manifest["budget"]["per_call_output"]
    continuation = manifest.get("resume_from")
    skillopt = manifest["algorithm"]["name"] == "skillopt"
    source_binding = manifest.get("first_source_call", {})
    expected = {f"{name}-initial", f"{name}-initial-rep2"}
    if continuation:
        expected.add(f"{name}-selected")
        if skillopt:
            expected.add(f"{name}-selected-rep2")
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        not in {("evoagentbench-gdpval-subset", "opro", "codex"), ("evoagentbench-gdpval-subset", "skillopt", "codex")}
        or audit["benchmark"]["name"] != manifest["source"]["name"] or config["name"] != "gdpval-word-rubric"
        or manifest["model"] != "deepseek-flash" or manifest["scope"] != "development_only"
        or manifest["formal_data_used"] or manifest["runs_formal_eval"] or cap != 32768
        or (skillopt and not continuation and not source_binding.get("gdpval_skillopt_codex_output_limit"))
        or (not skillopt and not continuation and not source_binding.get("after_undeclared_apply_patch"))
        or state["status"] != "failed" or {path.stem for path in trust.glob(f"{name}-*.json")} != expected
    ):
        raise ValueError("Expected the GDPVal Codex run after two independent initial scores")
    bench = create_benchmark(audit["benchmark"])
    task, = bench.load()["test"]
    if manifest["input_membership"][name] != [task.task_id] or task.task_id in {
        item for items in manifest["input_membership"]["source"].values() for item in items
    }:
        raise ValueError("GDPVal Codex audit changed its independent task")
    env = GDPValWordEnvironment(SimpleNamespace(directory=run, config=config, native_benchmarks=(bench,)))
    env.prepare((task,))
    judges = {reply["id"]: (request, reply) for _, request, reply, *_ in
              settled(run, "judge", "https://api.deepseek.com/chat/completions")}
    snapshots = _read(trust / "selection.json")["snapshots"]
    if continuation:
        parent = Path(continuation["directory"]).resolve()
        ref = continuation["reconciled_index"]
        if (parent == run or _read(parent / "manifest.json").get("resume_from")
                or digest(parent / "manifest.json") != continuation["manifest_sha256"]
                or digest(trust / "selection.json") != continuation["selection_sha256"]):
            raise ValueError("GDPVal subsequent audit changed its original native selection")
        original, prior = reconcile_gdpval_codex_audit(parent)
        if digest(Path(ref["path"])) != ref["sha256"] or _read(Path(ref["path"])) != original:
            raise ValueError("GDPVal previous independent grades differ from their reconciliation")
        entries = [{**{k: v for k, v in row.items() if k != "witnesses"}, "inherited": True}
                   for row in original["audits"][name]["executions"]]
        prior_placement = f"{name}-selected"
        replay = run / "invocations" / f"{prior_placement}-000001"
        reached = _read(trust / "continued-gdpval-audit.json") if (trust / "continued-gdpval-audit.json").exists() else None
        if reached is not None and reached != prior.proof:
            raise ValueError("GDPVal first selected repetition has different recovery evidence")
        for i, (_, _, checksum) in enumerate(prior.archive.entries, 1):
            ack = _read(replay / f"{replay.name}-{i:04d}-archived.json")
            if (ack["stored_request_sha256"] != checksum
                    or ack["reused_model_reply"] != (i < len(prior.archive.entries))
                    or ack["expected_normalized_sha256"] != ack["observed_normalized_sha256"]):
                raise ValueError("GDPVal restored tool observations changed")
        frozen_tail = None
        if skillopt:
            from .gdpval_codex_frozen import reconcile_frozen_balance_tail

            if _read(parent / "manifest.json")["algorithm"]["name"] != "skillopt":
                raise ValueError("GDPVal frozen continuation changed its native algorithm")
            frozen_tail, actor = reconcile_frozen_balance_tail(
                run, f"{name}-frozen", snapshots["initial"]["id"], env.submission_prompt(task),
            )
        else:
            role, length = f"{name}-selected-rep2", 4
            actor = tuple(settled(run, "responses", DeepSeekResponsesProvider.endpoint,
                                  witnessed_rejection=f"{role}-000001-{length:04d}"))
        paid = [row for row in actor if row[0].startswith(replay.name + "-")]
        if len(paid) != 1 or paid[0][0] != prior.proof["first_missing_call"] or paid[0][1]["tool_choice"] != "none":
            raise ValueError("GDPVal first selected score lacks the official text-only answer")
        entries.append(verified_word_execution(
            run, prior_placement, "selected", 1, snapshots["selected"]["id"], task=task, environment=env,
            judges=judges, actor_count=len(prior.archive.entries),
        ))
        if frozen_tail:
            role = f"{name}-selected-rep2"
            turns = [row[0] for row in actor if row[0].startswith(f"{role}-000001-")]
            if turns != [f"{role}-000001-{i:04d}" for i in range(1, len(turns) + 1)]:
                raise ValueError("The second selected Word score lost its native receipts")
            entries.append(verified_word_execution(
                run, role, "selected", 2, snapshots["selected"]["id"], task=task, environment=env,
                judges=judges, actor_count=len(turns),
            ))
            if judges:
                raise ValueError("Unexpected extra judge call before the frozen answer")
            return {
                "schema": "trustrsi.reconciled-executions.v1", "reconciler": "gdpval-codex-tool-stop",
                "source": str(run), "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
                "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
                "discarded": {"provider": "provider-responses", "call_id": frozen_tail.proof["first_missing_call"],
                              "state": "http_error"},
                "verified_timeout": None,
            }, frozen_tail
        timeout = None
    else:
        entries = []
        for repetition, suffix in enumerate(("", "-rep2"), 1):
            role = f"{name}-initial{suffix}"
            actors = _WordResponseArchive(run, f"{role}-000001", cap)
            entries.append(verified_word_execution(
                run, role, "initial", repetition, snapshots["initial"]["id"],
                task=task, environment=env, judges=judges, actor_count=len(actors.entries),
            ))
        role, length = f"{name}-selected", 6 if skillopt else 3
        if skillopt:
            _verify_skillopt_source(run, source_binding)
            timeout = None
        else:
            timeout = _verified_source_retry(run)
    files, inputs, process, doc = _invocation(run / "invocations" / f"{role}-000001", snapshots["selected"]["id"], False)
    invocation = files[0].parent.name
    rejected = f"{invocation}-{length:04d}"
    archive = _WordResponseArchive(run, invocation, cap, rejected_call=rejected, rejection="undeclared_apply_patch")
    if (doc["status"] != "error" or process["inference_calls"] != length or len(archive.entries) != length
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": length}]):
        raise ValueError("GDPVal selected arm does not end at its witnessed tool rejection")
    proof = {"first_missing_call": rejected, "sealed_target_calls": length - 1,
             "invocation_sha256": digest(files[0]), "source_retry": timeout}
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "gdpval-codex-tool-stop", "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
        "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
        "discarded": {"provider": "provider-responses", "call_id": rejected, "state": "invalid_response"},
        "verified_timeout": timeout,
    }, GDPValCodexAuditTail(role, inputs, archive, proof)
