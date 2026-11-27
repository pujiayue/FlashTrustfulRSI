"""Reopen a stateless target interrupted during its first source task."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import re

from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json


def checkout_request(request):
    """Normalize only the native loader's two temporary resource path headers."""
    messages = request["messages"]
    if not messages or messages[0].get("role") != "system":
        raise ValueError("Missing OpenCode system message")
    pattern = (
        r"(?m)^Instructions from: (/tmp/checkout-[a-z0-9_]{8})/(AGENTS\.md|SOUL\.md)$"
    )
    text = messages[0]["content"]
    paths = re.findall(pattern, text)
    if (
        len(paths) != 2
        or {name for _, name in paths} != {"AGENTS.md", "SOUL.md"}
        or paths[0][0] != paths[1][0]
    ):
        raise ValueError("Unexpected OpenCode resource headers")
    normalized = re.sub(pattern, r"Instructions from: <native checkout>/\2", text)
    return {
        **request,
        "messages": [{**messages[0], "content": normalized}, *messages[1:]],
    }


def hermes_request(request):
    """Compare the three sandbox-advertised directories by role, only in the system header."""
    messages = request["messages"]
    if not messages or messages[0].get("role") != "system":
        raise ValueError("Missing Hermes system header")
    text = messages[0]["content"]
    prefixes = (
        ("Active Hermes profile: default. Other profiles (if any) live under ", "checkout-", "/profiles/<name>/"),
        ("Current working directory: ", "flashrsi-hermes-", "/work"),
        ("Scratch directory: ", "flashrsi-hermes-shell-", "/scratch"),
    )
    for label, prefix, suffix in prefixes:
        pattern = "^" + re.escape(label + "/tmp/" + prefix) + "[a-z0-9_]{8}" + re.escape(suffix) + r"(?=$|[. ])"
        text, count = re.subn(pattern, lambda _: label + "<native " + prefix.rstrip("-") + ">" + suffix,
                              text, flags=re.MULTILINE)
        if count != 1:
            raise ValueError("Unexpected Hermes directory header")
    return {**request, "messages":[{**messages[0], "content":text}, *messages[1:]]}


class FirstSourceCall:
    """Replay the settled tool turns in order, then bill only new turns."""

    call = "source-000001-0001"

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        old = json.loads(manifest.read_bytes())
        state = json.loads((self.source / "status.json").read_bytes())
        limit = recipe["target"].get("process_cpu_seconds")
        if (
            digest(manifest) != binding["manifest_sha256"]
            or old["image"] != image
            or old["upstream_commit"] != upstream
            or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash"
            or old["harness"] not in {"opencode", "openclaw", "hermes"}
            or old["source"]["name"] != "aime"
            or old.get("environments")
            or state.get("status") != "failed"
            or state.get("error") != "Container runtime deadline exceeded"
            or type(limit) is not int
            or not 1 <= limit <= 60
            or old["target"]
            != {k: v for k, v in recipe["target"].items() if k != "process_cpu_seconds"}
        ):
            raise ValueError(
                "Expected the original timed-out development recipe plus a bounded tool CPU limit"
            )
        for key in (
            "source",
            "audits",
            "algorithm",
            "audit_schedule",
            "data_sha256",
            "budget",
            "worker",
            "harness",
            "controlled_instruction",
            "model",
            "evaluators",
            "environments",
            "frozen_control",
        ):
            if recipe.get(key) != old.get(key):
                raise ValueError(f"Source continuation changed {key}")
        invocation = self.source / "invocations/source-000001"
        if (
            list((self.source / "invocations").iterdir()) != [invocation]
            or list(invocation.iterdir()) != [invocation / "input.json"]
            or (self.source / "trust/selection.json").exists()
            or (self.source / "trust/events.json").exists()
        ):
            raise ValueError(
                "Resume requires a single unfinished first source invocation"
            )
        self.input = json.loads((invocation / "input.json").read_bytes())
        db = self.source / "provider-chat/deepseek-debug.sqlite3"
        if list(self.source.glob("provider-*/*.sqlite3")) != [db]:
            raise ValueError("Unexpected additional provider ledger")
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            settings = json.loads(
                conn.execute("SELECT value FROM settings").fetchone()[0]
            )
            rows = conn.execute(
                "SELECT call_id,status,request_hash,request,response FROM calls ORDER BY call_id"
            ).fetchall()
        endpoint = "https://api.deepseek.com/chat/completions"
        if not rows or settings.get("endpoint") != endpoint:
            raise ValueError("Expected the original official chat ledger")
        self.harness = old["harness"]
        self.replies = []
        self.position = 0
        self.input_tokens = self.output_tokens = 0
        self.seal = {"original": str(invocation), "input_sha256": digest(invocation / "input.json"),
                     "process_cpu_seconds": limit}
        for number, (call, status, checksum, q, a) in enumerate(rows, 1):
            if (call != f"source-000001-{number:04d}" or status != "success"
                    or sha256((endpoint + "\0" + q).encode()).hexdigest() != checksum):
                raise ValueError("Unmatched or unsettled source request")
            request, response = json.loads(q), json.loads(a)
            if (request["model"] != "deepseek-flash" or response["choices"][0]["finish_reason"] != "tool_calls"
                    or not response["choices"][0]["message"].get("tool_calls") or "/tmp/checkout-" in a
                    or (self.harness == "hermes" and "/tmp/flashrsi-hermes-" in a)):
                raise ValueError("Expected a settled official tool request")
            usage = response["usage"]
            for key in ("prompt_tokens", "completion_tokens"):
                if type(usage.get(key)) is not int or usage[key] < 0:
                    raise ValueError("Missing original token accounting")
            self.input_tokens += usage["prompt_tokens"]
            self.output_tokens += usage["completion_tokens"]
            self.replies.append((call, request, response, {**self.seal, "call_id": call,
                                 "provider_request_sha256": checksum,
                                 "provider_response_sha256": sha256(a.encode()).hexdigest()}))

    @property
    def used(self):
        return self.position == len(self.replies)

    def remaining_budget(self, budget):
        from dataclasses import replace
        return replace(budget, requests=budget.requests - len(self.replies),
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, out, payload, invoke):
        config = dict(payload["config"])
        if (
            config.pop("_trust_process_cpu_seconds", None)
            != self.seal["process_cpu_seconds"]
            or Path(config["source_dir"]).resolve() != out.parents[1] / "seed"
            or Path(self.input["config"]["source_dir"]).resolve()
            != self.source / "seed"
        ):
            raise ValueError("Unexpected continuation limits or seed")
        config["source_dir"] = self.input["config"]["source_dir"]
        if {**payload, "config": config} != self.input:
            raise ValueError("Source invocation differs from the original")

        def chat(protocol, body, request_id=None):
            if not self.used:
                expected, prior, response, receipt = self.replies[self.position]
                if protocol != "chat" or request_id != expected:
                    raise ValueError("Unexpected order in continued source calls")
                current = {"thinking": {"type": "disabled"}, "stream": False, **body}
                if "max_completion_tokens" in current:
                    current["max_tokens"] = current.pop("max_completion_tokens")
                if self.harness == "opencode":
                    current, prior = checkout_request(current), checkout_request(prior)
                elif self.harness == "hermes":
                    current, prior = hermes_request(current), hermes_request(prior)
                if current != prior:
                    raise ValueError("Native request differs from the official receipt at " + expected)
                self.position += 1
                filename = "reused-first-call.json" if self.position == 1 else expected + "-reused.json"
                write_json(out / filename, receipt)
                return response
            if any(request_id == call for call, *_ in self.replies):
                raise ValueError("Repeated settled source request")
            return invoke(protocol, body, request_id=request_id)

        return chat
