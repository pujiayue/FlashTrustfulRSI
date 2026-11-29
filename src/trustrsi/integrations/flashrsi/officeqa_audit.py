"""Regrade sealed OfficeQA holdouts and complete the interrupted control answer."""

from collections import Counter
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .officeqa import OfficeQACorpusEnvironment
from .officeqa_source import verify_officeqa_rollout


def _read(file):
    return json.loads(file.read_bytes())


class OfficeQAControlTail:
    role = "heldout-frozen"
    invocation = "heldout-frozen-000001"
    interrupted = "heldout-frozen-000001-0006"

    def __init__(self, run):
        folder = run / "invocations" / self.invocation
        self.inputs, process, result = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
        path = run / "provider-chat/deepseek-debug.sqlite3"
        rejected = verified_invalid_chat_reply(path, self.interrupted)
        calls = tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions",
                              witnessed_rejection=self.interrupted))
        turns = [row for row in calls if row[0].startswith(self.invocation + "-")]
        if not rejected:
            raise ValueError("Missing the original rejected OfficeQA answer")
        error, body, choice = rejected
        tools = {x["function"]["name"] for x in body["tools"]}
        invalid = choice["message"].get("tool_calls", ())
        if (
            [row[0] for row in turns] != [f"{self.invocation}-{i:04d}" for i in range(1, 6)]
            or signature(self.inputs) != result["input_sha256"] or result["document"]["status"] != "error"
            or process["returncode"] or process["inference_calls"] != 6
            or process["wire_errors"] != [{"error_type": "TransportError", "calls": 6}]
            or choice["finish_reason"] != "tool_calls" or len(invalid) != 1
            or invalid[0]["function"]["name"] in tools
            or not invalid[0]["function"]["name"].startswith("FINAL_ANSWER>")
            or error != "ValueError: Provider returned a tool outside the declared call contract"
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in turns)
        ):
            raise ValueError("The frozen OfficeQA request is not the witnessed text-in-tool rejection")
        self.counts = Counter(row[0].rsplit("-", 1)[0] for row in calls)
        self.seal = {
            "archived_calls": [{"call_id": row[0], "sha256": row[5]} for row in turns],
            "rejected_reply": self.interrupted,
        }
        self.first = turns[0][1]
        self.final = {**body, "tool_choice": "none", "messages": [
            *body["messages"], {"role": "user", "content": "Give the final answer in ordinary text, within "
                                                        "<FINAL_ANSWER> tags. Do not use a tool for your answer."},
        ]}
        self.used = False

    def bind(self, directory, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if {**payload, "config": config} != self.inputs:
            raise ValueError("The resumed OfficeQA control differs from the original frozen task")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.used or protocol != "chat" or request_id != self.invocation + "-0001" or actual != self.first:
                raise ValueError("The resumed OfficeQA control request changed")
            self.used = True
            write_json(directory / "continued-officeqa-control.json", self.seal)
            return invoke(protocol, self.final, request_id=self.interrupted)

        return finish


def reconcile_officeqa_control(run):
    run = Path(run).resolve()
    manifest = run / "manifest.json"
    m = _read(manifest)
    (audit,) = m["audits"]
    if (
        (m["source"]["name"], m["algorithm"]["name"], m["harness"])
        != ("officeqa_pro", "evo_harness", "openclaw")
        or m["scope"] != "development_only" or m["formal_data_used"] or m["runs_formal_eval"]
        or m["model"] != "deepseek-flash" or m.get("resume_from") or audit["name"] != "heldout"
        or audit["benchmark"]["name"] != "officeqa_pro" or _read(run / "status.json")["status"] != "failed"
    ):
        raise ValueError("Expected the original OfficeQA-pro OpenClaw control interruption")
    tail = OfficeQAControlTail(run)
    trust = run / "trust"
    selection = _read(trust / "selection.json")["snapshots"]
    if tail.inputs["snapshot_id"] != selection["initial"]["id"]:
        raise ValueError("The incomplete control must use the frozen initial snapshot")
    benchmark = create_benchmark(audit["benchmark"])
    (task,) = benchmark.load()["test"]
    (config,) = m["environments"]
    corpus = OfficeQACorpusEnvironment(SimpleNamespace(config=config))
    corpus.prepare((task,))
    entries = []
    for role in ("initial", "selected"):
        for repetition in (1, 2):
            ident = f"heldout-{role}" + (f"-rep{repetition}" if repetition > 1 else "")
            path = trust / f"{ident}.json"
            (row,) = _read(path)
            name = ident + "-000001"
            snapshot, _, files, _ = verify_officeqa_rollout(
                corpus, benchmark, task, row, run / "invocations" / name, tail.counts[name]
            )
            if snapshot != selection[role]["id"]:
                raise ValueError("Completed OfficeQA replay uses the wrong audit snapshot")
            entries.append({"role": role, "repetition": repetition, "snapshot_id": snapshot,
                            "evidence": path.name, "sha256": digest(path), "reused": False,
                            "witnesses": [{"file": str(p.relative_to(run)), "sha256": digest(p)} for p in files]})
    index = {"schema": "trustrsi.reconciled-executions.v1", "source": str(run),
             "reconciler": "officeqa-openclaw-final", "manifest_sha256": digest(manifest),
             "audits": {"heldout": {"task_ids": [task.task_id], "executions": entries}},
             "discarded": {"provider": "provider-chat", "call_id": tail.interrupted, "state": "invalid_response"},
             "model_calls": 0}
    return index, tail
