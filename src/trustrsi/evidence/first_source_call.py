"""Reopen a stateless target interrupted inside the first issued tool call."""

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


class FirstSourceCall:
    """Feed one authenticated reply into the native loop, then bill only new turns."""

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
            or old["harness"] not in {"opencode", "openclaw"}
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
                "SELECT call_id,status,request_hash,request,response FROM calls"
            ).fetchall()
        if len(rows) != 1:
            raise ValueError(
                "First source continuation requires exactly one provider receipt"
            )
        call, status, checksum, q, a = rows[0]
        endpoint = "https://api.deepseek.com/chat/completions"
        if (
            settings.get("endpoint") != endpoint
            or call != self.call
            or status != "success"
            or sha256((endpoint + "\0" + q).encode()).hexdigest() != checksum
        ):
            raise ValueError("Original provider request is unverified")
        self.request, self.response = json.loads(q), json.loads(a)
        if (
            self.request["model"] != "deepseek-flash"
            or self.response["choices"][0]["finish_reason"] != "tool_calls"
            or "/tmp/checkout-" in a
        ):
            raise ValueError("Expected a settled official tool request")
        self.seal = {
            "original": str(invocation),
            "input_sha256": digest(invocation / "input.json"),
            "provider_request_sha256": checksum,
            "provider_response_sha256": sha256(a.encode()).hexdigest(),
            "process_cpu_seconds": limit,
        }
        self.harness = old["harness"]
        self.used = False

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
            if request_id == self.call and not self.used:
                canonical = {"thinking": {"type": "disabled"}, "stream": False, **body}
                if "max_completion_tokens" in canonical:
                    canonical["max_tokens"] = canonical.pop("max_completion_tokens")
                current, prior = canonical, self.request
                if self.harness == "opencode":
                    current, prior = checkout_request(current), checkout_request(prior)
                if protocol != "chat" or current != prior:
                    raise ValueError(
                        "Native first request differs from the official receipt"
                    )
                self.used = True
                write_json(out / "reused-first-call.json", self.seal)
                return self.response
            if not self.used or request_id == self.call:
                raise ValueError("Unexpected order in continued source calls")
            return invoke(protocol, body, request_id=request_id)

        return chat
