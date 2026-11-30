"""Complete an RSE workbook holdout that ended without an explicit submission."""

import json
from pathlib import Path
import shlex
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.evidence.first_source_call import checkout_request
from trustrsi.integrations.flashrsi import create_benchmark

from .rse_receipts import verified_rse_row
from .rse_workbooks import RSEWorkbookEnvironment, RSEWorkbookTools
from .spreadsheetbench2_receipts import (
    SpreadsheetAuditTail, _bundle_listing, _HERMES_ENV_LISTING, _matching_calls, _snapshot_invocation,
)


def _read(path):
    return json.loads(path.read_bytes())


def _checked_submit_reply(response):
    (choice,) = response["choices"]
    (call,) = choice["message"].get("tool_calls") or ()
    command = shlex.split(json.loads(call["function"]["arguments"])["command"])
    allowed = (
        ["python", "/workspace/environment/tool.py", "workbook_submit", "{}"],
        ["cd", "/workspace", "&&", "python", "environment/tool.py", "workbook_submit", "{}"],
    )
    if choice["finish_reason"] != "tool_calls" or call["function"]["name"] != "bash" or command not in allowed:
        raise ValueError("Expected the declared workbook submission command")
    return response


class _WorkbookSubmissionTail(SpreadsheetAuditTail):
    recovered_submission = None
    supplement_ledger = None

    def _normalize(self, request, source_dir):
        request = super()._normalize(request, source_dir)
        commands = {
            item["id"] for message in request["messages"] if message["role"] == "assistant"
            for item in message.get("tool_calls") or ()
            if item["function"]["name"] == "bash" and json.loads(item["function"]["arguments"]).get("command")
            == "ls -la /workspace; ls -la /workspace/environment 2>/dev/null"
        }
        messages = [
            {**message, "content": _HERMES_ENV_LISTING.sub(r"\1 <bundle time> \2", _bundle_listing(message["content"]))}
            if message["role"] == "tool" and message.get("tool_call_id") in commands else message
            for message in request["messages"]
        ]
        return {**request, "messages": messages}

    def bind(self, out, payload, invoke):
        replay = super().bind(out, payload, invoke)

        def continue_submission(protocol, body, request_id=None):
            replacing_final = len(self.replies) == 1
            previous = replay(protocol, body, request_id)
            if not replacing_final:
                return previous
            (bash,) = (item for item in body["tools"] if item["function"]["name"] == "bash")
            (final,) = previous["choices"]
            messages = [*body["messages"], {"role": "assistant", "content": final["message"]["content"]},
                        {"role": "user", "content": "Submit the current workbook now. Use the declared bash tool to call "
                                                    "python /workspace/environment/tool.py workbook_submit '{}'. "
                                                    "Do not make further edits or describe a hypothetical submission."}]
            updated = {**body, "messages": messages, "tools": [bash],
                       "tool_choice": {"type": "function", "function": {"name": "bash"}}}
            if self.recovered_submission:
                original, observed, response, _, _, checksum = self.recovered_submission
                current = {"stream": False, "thinking": {"type": "disabled"}, **updated}
                if "max_completion_tokens" in current:
                    current["max_tokens"] = current.pop("max_completion_tokens")
                if (request_id != original or self._normalize(checkout_request(current), payload["config"]["source_dir"])
                        != self._normalize(checkout_request(observed), self.archive["config"]["source_dir"])):
                    raise ValueError("Archived workbook submission request changed")
                self.proof["reused_submission_request_sha256"] = checksum
            else:
                response = invoke(protocol, updated, request_id=request_id)
            self.proof["submission_call"] = request_id
            return _checked_submit_reply(response)

        return continue_submission


def _attach_paid_submission(tail, run, reference):
    from trustrsi.deepseek_debug import ledger_status

    prior = Path(reference["directory"]).resolve()
    manifest_path = prior / "manifest.json"
    m = _read(manifest_path)
    binding = m["resume_from"]
    database = prior / "provider-chat" / "deepseek-debug.sqlite3"
    state = _read(prior / "status.json")
    if (
        set(reference) != {"directory", "manifest_sha256", "provider_sha256"}
        or digest(manifest_path) != reference["manifest_sha256"] or digest(database) != reference["provider_sha256"]
        or Path(binding["directory"]).resolve() != run or binding["manifest_sha256"] != digest(run / "manifest.json")
        or m["formal_data_used"] or m["runs_formal_eval"] or state["status"] != "failed"
        or any((prior / "environment-rse-workbook").glob("*/submission.xlsx"))
    ):
        raise ValueError("Expected the archived submission reply that the local checker did not execute")
    (reply,) = tuple(settled(prior, "chat", "https://api.deepseek.com/chat/completions"))
    if reply[0] != f"{tail.invocation}-0010":
        raise ValueError("Archived workbook submission reply belongs to another step")
    _checked_submit_reply(reply[2])
    tail.recovered_submission = reply
    tail.supplement_ledger = ledger_status(database.parent)


def reconcile_rse_audit_delivery(run, prior_submission=None):
    run = Path(run).resolve()
    trust = run / "trust"
    manifest, state = (_read(run / name) for name in ("manifest.json", "status.json"))
    (audit,), (config,) = manifest["audits"], manifest["environments"]
    name = audit["name"]
    if (
        (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        != ("rse-spreadsheetbench-verified", "meta_harness", "opencode")
        or audit["benchmark"]["name"] != manifest["source"]["name"]
        or config["name"] != "rse-workbook-native" or manifest["model"] != "deepseek-flash"
        or manifest["scope"] != "development_only" or manifest["formal_data_used"] or manifest["runs_formal_eval"]
        or manifest.get("resume_from") or state["status"] != "failed"
        or state["error"] != "RSE workbook task needs a finished native run and an explicit submission"
        or {path.stem for path in trust.glob(f"{name}-*.json")}
        != {f"{name}-initial", f"{name}-initial-rep2", f"{name}-selected"}
    ):
        raise ValueError("Expected the original RSE development submission interruption")

    benchmark = create_benchmark(audit["benchmark"])
    (task,) = benchmark.load()["test"]
    if manifest["input_membership"][name] != [task.task_id] or task.task_id in {
        t for ids in manifest["input_membership"]["source"].values() for t in ids
    }:
        raise ValueError("RSE holdout task differs from the frozen developer split")
    scorer = RSEWorkbookEnvironment(SimpleNamespace(directory=run, config=config, native_benchmarks=(benchmark,)))
    scorer.prepare((task,))
    _, _, workbook, workbook_sha = scorer.tasks[task.task_id, task.metadata["task_checksum"]]
    identity = {"task_id": task.task_id, "task_checksum": task.metadata["task_checksum"],
                "input_workbook_sha256": workbook_sha}
    requests = tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
    snapshots = _read(trust / "selection.json")["snapshots"]
    entries = []
    for role, rep in (("initial", 1), ("initial", 2), ("selected", 1)):
        arm = f"{name}-{role}" + ("-rep2" if rep == 2 else "")
        path = trust / f"{arm}.json"
        (raw,) = _read(path)
        snap = snapshots[role]["id"]
        _, _, event, _ = verified_rse_row(run, raw, f"{arm}-000001", benchmark, scorer, (task,), snap, requests)
        artifact = Path(event["artifact"]).resolve()
        episode = artifact.parents[1]
        paths = [episode / "execution.json", episode / "submission.xlsx", artifact]
        entries.append({"role": role, "repetition": rep, "snapshot_id": snap, "evidence": path.name,
                        "sha256": digest(path), "reused": False,
                        "witnesses": [{"file": str(f.relative_to(run)), "sha256": digest(f)} for f in paths]})

    role = f"{name}-selected-rep2"
    files, inputs, process, document = _snapshot_invocation(run, role, snapshots["selected"]["id"])
    inv = files[0].parent.name
    calls = _matching_calls(requests, inv, process["inference_calls"])
    terminal = calls[-1]
    (last,) = terminal[2]["choices"]
    (failed_path, failed), = ((path, record) for path in scorer.root.glob("*/execution.json")
                              if (record := _read(path))["status"] == "incomplete")
    if (len(calls) != 10 or process["wire_errors"] or inputs["environment"] != identity
            or any(failed[k] != v for k, v in identity.items()) or failed_path.with_name("submission.xlsx").exists()
            or document["status"] != "finished" or document["output"] != last["message"]["content"]
            or last["finish_reason"] != "stop" or last["message"].get("tool_calls")
            or not any(tool["function"]["name"] == "bash" for tool in terminal[1]["tools"])):
        raise ValueError("The RSE arm does not match its sealed partial workbook context")
    with TemporaryDirectory(prefix="trustrsi-rse-delivery-audit-") as temp:
        tools = RSEWorkbookTools(workbook, Path(temp) / "submission.xlsx", identity)
        for item in failed["tools"]:
            tools.call({key: item[key] for key in ("name", "arguments")})
        if tools.records != failed["tools"] or tools.submitted:
            raise ValueError("The original partial RSE workbook observations changed")

    tail = _WorkbookSubmissionTail("opencode", files, role, calls)
    if prior_submission:
        _attach_paid_submission(tail, run, prior_submission)
    return {"schema": "trustrsi.reconciled-executions.v1", "reconciler": "rse-workbook-delivery",
            "source": str(run), "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
            "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
            "pending_witnesses": [{"file": str(f.relative_to(run)), "sha256": digest(f)} for f in (*files, failed_path)],
            **({"prior_submission": prior_submission} if prior_submission else {})}, tail
