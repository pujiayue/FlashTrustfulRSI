"""Resume a scoped SymPy holdout after a rejected Claude Code tool response."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from contextlib import closing
from threading import Event
from types import SimpleNamespace

from trustrsi.evidence.claude_source import canonical_request
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL, validate_message
from trustrsi.provider import write_json

from .swe_bench import TASKS


def software_witnesses(manifest):
    from flashrsi.integrations import _swe_grade

    if manifest["environments"] != [{"name": "swe-sympy-localized"}]:
        raise ValueError("Expected the pinned localized algebra environment")

    def verify(row, snapshot_id):
        task = row["task"]
        task_id, location, _, _, image = TASKS["test"]
        patch, verdict = row["messages"][-2:]
        model_patch = patch.get("model_patch")
        identity = dict(task_id=task_id, snapshot_id=snapshot_id, image_id=image,
                        task_checksum=task["metadata"]["task_checksum"])
        if (
            task["task_id"] != task_id
            or any(record.get(k) != v for record in (patch, verdict) for k, v in identity.items())
            or patch["type"] != "SWEBenchPatch"
            or patch["base_commit"] != task["metadata"]["base_commit"]
            or not isinstance(model_patch, str)
            or (model_patch and not model_patch.startswith(f"--- a/{location}\n+++ b/{location}\n"))
            or (not model_patch and verdict["patch_successfully_applied"] is not False)
            or verdict["type"] != "SWEBenchVerifier"
            or verdict["evaluator_revision"] != _swe_grade.REVISION
            or verdict["official_evaluation_performed"] is not True
            or type(verdict["resolved"]) is not bool
            or row["metrics"]["resolved"] != float(verdict["resolved"])
            or (verdict["resolved"] and not verdict["patch_successfully_applied"])
        ):
            raise ValueError("Sealed SWE grade does not match the original scoped task")
        return [], 2, ()

    return verify


def _failed_grep_request(body):
    request = canonical_request(body)
    (call,) = request["messages"][-2]["content"]
    (observation,) = request["messages"][-1]["content"]
    marker = ". Note: your current working directory is "
    missing, sep, directory = observation["content"].rpartition(marker)
    if (
        not sep or re.fullmatch(r"/tmp/flashrsi-claude-code-[\w-]+/work\.", directory) is None
        or call["type"] != "tool_use" or call["name"] != "Grep"
        or observation["type"] != "tool_result" or observation.get("is_error") is not True
        or observation["tool_use_id"] != call["id"]
        or missing != "Path does not exist: " + call["input"]["path"]
    ):
        raise ValueError("Expected the original failed read-only Grep observation")
    # The path Grep tried is part of the immutable tool reply. The suffix reports the new process cwd.
    observation["content"] = missing + marker + "<isolated checkout>."
    return request


class SweClaudeAuditTail:
    """Replay matched accepted turns and replace only the rejected inference."""

    def __init__(self, run, manifest, index):
        discarded = index["discarded"]
        call_id = discarded["call_id"]
        audit = manifest["audits"][0]["name"]
        self.role = f"{audit}-selected"
        self.invocation = f"{self.role}-000001"
        if (
            manifest["scope"] != "development_only"
            or manifest["formal_data_used"]
            or manifest["algorithm"]["name"] != "opro"
            or manifest["source"]["name"] != "evoagentbench-software-subset"
            or manifest.get("resume_from")
            or discarded["provider"] != "provider-messages"
            or call_id != f"{self.invocation}-0002"
        ):
            raise ValueError("Expected the original localized software audit interruption")
        path = run / "invocations" / self.invocation
        self.inputs = json.loads((path / "input.json").read_bytes())
        process = json.loads((path / "process.json").read_bytes())
        result = json.loads((path / "result.json").read_bytes())
        self.original = run
        self.expected = [
            (name, canonical_request(body), reply, checksum)
            for name, body, reply, _, _, checksum in settled(
                run, "messages", MESSAGES_URL, witnessed_rejection=call_id
            )
            if name.startswith(f"{self.invocation}-")
        ]
        db = run / "provider-messages/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            raw, checksum, reply = conn.execute(
                "SELECT request,request_hash,response FROM calls WHERE call_id=?", (call_id,)
            ).fetchone()
        refusal = json.loads(reply)
        request = json.loads(raw)
        validate_message(refusal)
        if (
            signature(self.inputs) != result["input_sha256"]
            or process["returncode"]
            or process["inference_calls"] != 2
            or result["document"]["status"] != "error"
            or [row[0] for row in self.expected] != [f"{self.invocation}-0001"]
            or [b["name"] for b in refusal["content"] if b["type"] == "tool_use"] != ["Bash"]
            or {b["name"] for b in request["tools"]} != {"Glob", "Grep", "Read", "Skill"}
            or sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest() != checksum
        ):
            raise ValueError("The interrupted turn is not the settled tool refusal")
        validate_message(self.expected[0][2])
        self.rejected = _failed_grep_request(request)
        self.rejected_id = call_id
        self.rejected_sha256 = checksum
        self.tails = {self.invocation: self}
        self.restored = []
        self.ready = Event()
        self.dispatched = False

    def take(self, output, payload):
        original_config = self.inputs["config"]
        source_dir = Path(payload["config"]["source_dir"]).resolve()
        rebased = {**payload, "config": {**payload["config"], "source_dir": original_config["source_dir"]}}
        if (
            self.dispatched or output.name != self.invocation
            or source_dir != (output.parents[1] / "seed").resolve()
            or Path(original_config["source_dir"]).resolve() != self.original / "seed"
            or rebased != self.inputs
        ):
            raise ValueError("Resumed scoped software invocation differs from the sealed input")
        return None

    def transport(self, provider, output):
        def invoke(protocol, body, request_id=None):
            if protocol != "anthropic" or self.dispatched:
                raise ValueError("Unexpected additional request after the localized final answer")
            name, request, reply, checksum = self.expected[0]
            if not self.restored:
                if request_id != name or canonical_request(body) != request:
                    raise ValueError("The settled localized software turn changed")
                self.restored.append({"call_id": name, "request_sha256": checksum})
                return deepcopy(reply)
            if request_id != self.rejected_id or _failed_grep_request(body) != self.rejected:
                raise ValueError("The localized software tool observation changed")
            final = deepcopy(body)
            final["messages"][-1]["content"].append({
                "type": "text",
                "text": "Use the method and context already provided. Return only the complete "
                        "replacement Python method in a code block. Finish without more tools.",
            })
            self.dispatched = True
            write_json(output / "continued-audit-turns.json", {
                "reused": self.restored, "retried_request": request_id,
                "rejected_request_sha256": self.rejected_sha256,
            })
            return provider.invoke(protocol, final, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, db=provider.db, invoke=invoke)

    def verify(self, destination):
        receipt = destination.parent / "invocations" / self.invocation / "continued-audit-turns.json"
        if not self.dispatched or len(self.restored) != len(self.expected) or not receipt.is_file():
            raise ValueError("Missing the original localized tool turn or its corrected response")
        write_json(destination / "continued-swe-claude-audit.json", {
            **json.loads(receipt.read_bytes()), "invocation_receipt_sha256": digest(receipt),
        })
