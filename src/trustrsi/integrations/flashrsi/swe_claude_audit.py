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

from trustrsi.evidence.claude_source import _working_directory, canonical_request
from trustrsi.evidence.claude_receipts import reconcile_claude_audit
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL, validate_message
from trustrsi.provider import write_json

from .swe_bench import TASKS


_FINAL_SOFTWARE = ("Use the method and context already provided. Return only the complete "
                   "replacement Python method in a code block. Finish without more tools.")


def _ask_for_replacement(body, *, text_only=False):
    final = deepcopy(body)
    final["messages"][-1]["content"].append({"type": "text", "text": _FINAL_SOFTWARE})
    if text_only:
        final["tool_choice"] = {"type": "none"}
    return final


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


def _rebase_readonly_paths(blocks, root, replacement):
    for block in blocks:
        if block.get("type") == "tool_use":
            if block.get("name") not in {"Grep", "Glob", "Read"}:
                raise ValueError("Expected a sealed read-only software tool")
            for key in ("path", "file_path"):
                value = block["input"].get(key)
                if isinstance(value, str) and (value == root or value.startswith(root + "/")):
                    if ".." in Path(value).parts:
                        raise ValueError("Archived software tool path escapes its checkout")
                    block["input"][key] = replacement + value[len(root):]
        if block.get("type") == "tool_result" and block.get("is_error") is True:
            value = block.get("content")
            if isinstance(value, str) and value.startswith(("Path does not exist: ", "EISDIR: ")):
                block["content"] = value.replace(root, replacement)


def _repeat_request(body):
    root = _working_directory(body)
    request = canonical_request(body)
    previous = []
    for message in request["messages"]:
        if isinstance(message["content"], list):
            _rebase_readonly_paths(message["content"], root, "<isolated checkout>")
            if message["role"] == "user":
                _order_empty_glob_results(previous, message["content"])
        previous = message["content"] if message["role"] == "assistant" else []
    return request


def _order_empty_glob_results(calls, results):
    """Match two identical parallel observations while keeping cache markers in place."""
    if not isinstance(calls, list) or len(calls) != 2 or len(results) != 2:
        return
    if not all(c.get("type") == "tool_use" and c.get("name") == "Glob" for c in calls):
        return
    if not all(
        r.get("type") == "tool_result" and r.get("content") == "No files found"
        and r.keys() <= {"type", "content", "tool_use_id", "cache_control"}
        for r in results
    ):
        return
    ids = [c["id"] for c in calls]
    if len(set(ids)) == 2 and set(ids) == {r.get("tool_use_id") for r in results}:
        for block, ident in zip(results, ids, strict=True):
            block["tool_use_id"] = ident


class SweClaudeAuditTail:
    """Replay matched accepted turns and replace only the rejected inference."""

    def __init__(self, run, manifest, index):
        discarded = index["discarded"]
        call_id = discarded["call_id"]
        audit = manifest["audits"][0]["name"]
        repeat = manifest.get("resume_from", {}).get("extend_audit_repeats") is True
        self.repeat = repeat
        self.role = f"{audit}-selected" + ("-rep2" if repeat else "")
        self.invocation = f"{self.role}-000001"
        domain = manifest["source"]["name"]
        turn = {"swe_bench": 1, "evoagentbench-software-subset": 2}.get(domain)
        if repeat and domain == "evoagentbench-software-subset":
            turn = 7
        self.request_key = _repeat_request if repeat else canonical_request
        if (
            manifest["scope"] != "development_only"
            or manifest["formal_data_used"]
            or manifest["algorithm"]["name"] != "opro"
            or turn is None
            or (repeat and domain != "evoagentbench-software-subset")
            or manifest["environments"] != [{"name": "swe-sympy-localized"}]
            or (manifest.get("resume_from") and not repeat)
            or discarded["provider"] != "provider-messages"
            or call_id != f"{self.invocation}-{turn:04d}"
        ):
            raise ValueError("Expected the original localized software audit interruption")
        path = run / "invocations" / self.invocation
        self.inputs = json.loads((path / "input.json").read_bytes())
        process = json.loads((path / "process.json").read_bytes())
        result = json.loads((path / "result.json").read_bytes())
        self.original = run
        self.expected = [
            (name, self.request_key(body), reply, checksum)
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
            or process["inference_calls"] != turn
            or result["document"]["status"] != "error"
            or [row[0] for row in self.expected] != [f"{self.invocation}-{i:04d}" for i in range(1, turn)]
            or [b["name"] for b in refusal["content"] if b["type"] == "tool_use"] != ["Bash"]
            or {b["name"] for b in request["tools"]} != {"Glob", "Grep", "Read", "Skill"}
            or sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest() != checksum
        ):
            raise ValueError("The interrupted turn is not the settled tool refusal")
        self.normalize = (_repeat_request if repeat else
                          _failed_grep_request if self.expected else canonical_request)
        self.archived_root = _working_directory(request) if repeat else None
        for _, _, response, _ in self.expected:
            validate_message(response)
            if repeat:
                _rebase_readonly_paths(deepcopy(response["content"]), self.archived_root, "<isolated checkout>")
        first_content = request["messages"][-1]["content"]
        if turn == 1 and (len(request["messages"]) != 1 or request["messages"][0]["role"] != "user"
                          or not isinstance(first_content, list) or [row["type"] for row in first_content] != ["text"]):
            raise ValueError("Expected the original software task before its first tool request")
        self.rejected = self.normalize(request)
        self.rejected_id = call_id
        self.rejected_sha256 = checksum
        self.tails = {self.invocation: self}
        self.restored = []
        self.ready = Event()
        self.dispatched = False
        self.continued = None

    @classmethod
    def after_settled_tool(cls, run, manifest):
        binding = manifest["resume_from"]
        origin = Path(binding["directory"]).resolve()
        old = json.loads((origin / "manifest.json").read_bytes())
        if (old["source"]["name"] != "swe_bench" or manifest["runs_formal_eval"] or manifest["formal_data_used"]
                or digest(origin / "manifest.json") != binding["manifest_sha256"]):
            raise ValueError("Expected the previous localized software turn")
        self = cls(origin, old, reconcile_claude_audit(origin))
        original_invocation = run / "invocations" / self.invocation
        receipt = json.loads((original_invocation / "continued-audit-turns.json").read_bytes())
        proc = json.loads((original_invocation / "process.json").read_bytes())
        [(call, request, reply, _, _, checksum)] = settled(run, "messages", MESSAGES_URL)
        validate_message(reply)
        tools = [block for block in reply["content"] if block["type"] == "tool_use"]
        inputs = json.loads((original_invocation / "input.json").read_bytes())
        result = json.loads((original_invocation / "result.json").read_bytes())
        if receipt != {"reused": [], "retried_request": self.rejected_id,
                       "rejected_request_sha256": self.rejected_sha256}:
            raise ValueError("Invalid software recovery receipt")
        if (
            call != self.rejected_id or canonical_request(request) != _ask_for_replacement(self.rejected)
            or proc["returncode"] or proc["inference_calls"] != 2
            or result["input_sha256"] != signature(inputs) or result["document"]["status"] != "error"
            or reply["stop_reason"] != "tool_use" or not tools
            or any(block["name"] not in {"Grep", "Glob", "Read"} for block in tools)
        ):
            raise ValueError("Expected the sealed read-only software tool request before final output")
        self.expected = [(call, self.rejected, reply, checksum)]
        self.rejected_id = f"{self.invocation}-0002"
        self.rejected_sha256 = None
        self.continued = run
        return self


    @classmethod
    def reconcile_settled_tool(cls, run, manifest):
        index = reconcile_claude_audit(run)
        if "discarded" in index:
            raise ValueError("Expected the first software read to be settled")
        tail = cls.after_settled_tool(run, manifest)
        return {**index, "reconciler": "swe-claude-read-completed"}, tail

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
            if len(self.restored) < len(self.expected):
                name, request, reply, checksum = self.expected[len(self.restored)]
                if request_id != name or self.request_key(body) != request:
                    raise ValueError("The settled localized software turn changed")
                self.restored.append({"call_id": name, "request_sha256": checksum})
                response = deepcopy(reply)
                if self.repeat:
                    _rebase_readonly_paths(response["content"], self.archived_root, _working_directory(body))
                return response
            if self.continued is not None:
                return self._after_tool(provider, output, protocol, body, request_id)
            if request_id != self.rejected_id or self.normalize(body) != self.rejected:
                raise ValueError("The localized software tool observation changed")
            self.dispatched = True
            write_json(output / "continued-audit-turns.json", {
                "reused": self.restored, "retried_request": request_id,
                "rejected_request_sha256": self.rejected_sha256,
            })
            return provider.invoke(protocol, _ask_for_replacement(body, text_only=self.repeat), request_id=request_id)

        return SimpleNamespace(budget=provider.budget, db=provider.db, invoke=invoke)

    def _after_tool(self, provider, output, protocol, body, request_id):
        request = canonical_request(body)
        (original, proposed, observed) = request["messages"]
        expected = self.expected[0][2]["content"]
        tool_ids = {item["id"] for item in expected if item["type"] == "tool_use"}
        (user,) = self.rejected["messages"]
        prompt = user["content"][0]["text"]
        *original_system, resource_notice = request["system"]
        comparable_fields = request.keys() - {"messages", "system"}
        if (
            request_id != self.rejected_id or original not in (user, {**user, "content": prompt})
            or original_system != self.rejected["system"] or set(resource_notice) != {"type", "text"}
            or resource_notice["type"] != "text"
            or re.fullmatch(r"<total_tokens>[0-9]+ tokens left</total_tokens>", resource_notice["text"]) is None
            or request.keys() != self.rejected.keys()
            or any(request[k] != self.rejected[k] for k in comparable_fields)
            or proposed != {"role": "assistant", "content": expected}
            or observed["role"] != "user" or not isinstance(observed["content"], list)
            or sorted(x["tool_use_id"] for x in observed["content"] if x["type"] == "tool_result")
            != sorted(tool_ids)
        ):
            raise ValueError("The software continuation changed the original read-only tool results")
        self.dispatched = True
        write_json(output / "continued-audit-turns.json", {"reused": self.restored,
            "archived_attempt": str(self.continued), "first_unissued_request": request_id})
        return provider.invoke(protocol, _ask_for_replacement(body, text_only=True), request_id=request_id)

    def verify(self, destination):
        receipt = destination.parent / "invocations" / self.invocation / "continued-audit-turns.json"
        if not self.dispatched or len(self.restored) != len(self.expected) or not receipt.is_file():
            raise ValueError("Missing the original localized tool turn or its corrected response")
        write_json(destination / "continued-swe-claude-audit.json", {
            **json.loads(receipt.read_bytes()), "invocation_receipt_sha256": digest(receipt),
        })
