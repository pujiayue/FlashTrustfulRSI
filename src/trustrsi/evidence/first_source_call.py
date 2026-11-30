"""Reopen a stateless source task at a settled, interrupted tool request."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import re

from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json
from .invocation_prefix import settled_spend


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


def _hermes_scratch(request):
    system = request["messages"][0]["content"]
    paths = re.findall(r"(?m)^Scratch directory: (/tmp/flashrsi-hermes-shell-[a-z0-9_]{8}/scratch)(?=$|[. ])", system)
    if len(paths) != 1:
        raise ValueError("Expected the declared Hermes scratch directory")
    return paths[0]


_HERMES_START = re.compile(
    r"(?m)^Conversation started: [A-Z][a-z]+, [A-Z][a-z]+ \d{1,2}, \d{4} \(UTC, UTC\+00:00\)$"
)


def _pin_hermes_start(request, original):
    """Retain the original conversation date when replaying a historical session."""
    messages = request["messages"]
    archived = _HERMES_START.findall(original["messages"][0]["content"])
    if len(archived) != 1 or messages[0]["role"] != "system":
        raise ValueError("Hermes replay has no unique conversation start")
    text, count = _HERMES_START.subn(archived[0], messages[0]["content"])
    if count != 1:
        raise ValueError("Hermes changed the session date format")
    return {**request, "messages": [{**messages[0], "content": text}, *messages[1:]]}



class FirstSourceCall:
    """Replay the settled tool turns in order, then bill only new turns."""

    hermes_math_limit = False
    pi_math_limit = False
    sealed_math_tail = False

    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        old = json.loads(manifest.read_bytes())
        state = json.loads((self.source / "status.json").read_bytes())
        limit = recipe["target"].get("process_cpu_seconds")
        self.hermes_math_limit = binding.get("hermes_math_limit") is True
        self.pi_math_limit = binding.get("pi_math_limit") is True
        self.sealed_math_tail = binding.get("sealed_math_tail") is True
        math_turns = None
        if self.sealed_math_tail:
            math_turns = {("darwinx", "hermes"): 10, ("evo_harness", "openclaw"): 5}.get(
                (old["algorithm"]["name"], old["harness"])
            )
            if (set(binding) != {"directory", "manifest_sha256", "sealed_math_tail"} or math_turns is None
                    or old["source"]["name"] != "aime" or old["scope"] != "development_only"
                    or old["formal_data_used"] or old.get("first_source_call")):
                raise ValueError("Expected a sealed development AIME calculation")
        old_target = {k: v for k, v in recipe["target"].items() if k != "process_cpu_seconds"}
        if self.hermes_math_limit and (
            set(binding) != {"directory", "manifest_sha256", "hermes_math_limit"}
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("aime", "arbor", "hermes")
            or old["formal_data_used"] or old.get("first_source_call")
        ):
            raise ValueError("Expected the witnessed Arbor math calculation on Hermes")
        if self.pi_math_limit:
            if (
                set(binding) != {"directory", "manifest_sha256", "pi_math_limit"}
                or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("aime", "evo_harness", "pi")
                or old["formal_data_used"] or old.get("first_source_call") or old_target["max_turns"] != 40
            ):
                raise ValueError("Expected the witnessed EvoHarness math calculation on Pi")
            old_target["max_turns"] = 32
        if (
            digest(manifest) != binding["manifest_sha256"]
            or old["image"] != image
            or old["upstream_commit"] != upstream
            or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash"
            or (old["harness"] not in {"opencode", "openclaw", "hermes"} and not self.pi_math_limit)
            or old["source"]["name"] not in {"aime", "evoagentbench-reasoning-subset"}
            or old.get("environments")
            or state.get("status") != "failed"
            or state.get("error") != "Container runtime deadline exceeded"
            or type(limit) is not int
            or not 1 <= limit <= 60
            or old["target"] != old_target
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
        self.invocation = binding.get("invocation", "source-000001")
        if not re.fullmatch(r"source-[0-9]{6}", self.invocation):
            raise ValueError("Invalid interrupted source invocation")
        invocations = self.source / "invocations"
        invocation = invocations / self.invocation
        preceding = sorted(path for path in invocations.iterdir() if path != invocation)
        if (
            list(invocation.iterdir()) != [invocation / "input.json"]
            or (self.source / "trust/selection.json").exists()
            or bool(preceding) != (self.source / "trust/events.json").is_file()
        ):
            raise ValueError(
                "Resume requires a single unfinished source invocation before selection"
            )
        self.prior = None
        if preceding:
            expected = [f"source-{i:06d}" for i in range(1, len(preceding)+2)]
            if (
                old["source"]["name"] != "aime"
                or [path.name for path in preceding] + [self.invocation] != expected
                or old["harness"] != "opencode" or old["algorithm"]["name"] != "gepa"
                or old["worker"]["type"] != "llm"
            ):
                raise ValueError("Expected a contiguous native GEPA/OpenCode source prefix")
            from .source_call_prior import CompletedChatSource

            self.prior = CompletedChatSource(self.source, preceding, self.invocation, limit)
        elif self.invocation != "source-000001":
            raise ValueError("Source prefix must begin with the first invocation")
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
        for call, status, checksum, q, a in rows:
            if (status != "success" or sha256((endpoint + "\0" + q).encode()).hexdigest() != checksum):
                raise ValueError("Unmatched or unsettled source request")
            request, response = json.loads(q), json.loads(a)
            usage = response["usage"]
            for key in ("prompt_tokens", "completion_tokens"):
                if type(usage.get(key)) is not int or usage[key] < 0:
                    raise ValueError("Missing original token accounting")
            self.input_tokens += usage["prompt_tokens"]
            self.output_tokens += usage["completion_tokens"]
            if self.prior is not None and call.rsplit("-", 1)[0] != self.invocation:
                continue
            allow_scratch = self.hermes_math_limit and call == "source-000001-0012"
            if allow_scratch:
                scratch = _hermes_scratch(request)
                aliases = set(re.findall(r"/tmp/flashrsi-hermes-[a-z0-9_-]+/scratch", a))
                if aliases != {scratch}:
                    raise ValueError("Unexpected scratch alias in the interrupted math request")
            if (call != f"{self.invocation}-{len(self.replies)+1:04d}"
                    or request["model"] != "deepseek-flash" or response["choices"][0]["finish_reason"] != "tool_calls"
                    or not response["choices"][0]["message"].get("tool_calls") or "/tmp/checkout-" in a
                    or (self.harness == "hermes" and "/tmp/flashrsi-hermes-" in a and not allow_scratch)):
                raise ValueError("Expected a settled official tool request")
            self.replies.append((call, request, response, {**self.seal, "call_id": call,
                                 "provider_request_sha256": checksum,
                                 "provider_response_sha256": sha256(a.encode()).hexdigest()}))
        if not self.replies:
            raise ValueError("Missing settled tool requests for the interrupted invocation")
        if self.sealed_math_tail:
            self._verify_math_transcript(math_turns)
        if self.hermes_math_limit and (self.prior is not None or len(self.replies) != 12):
            raise ValueError("The interrupted Hermes calculation must preserve its 12 settled requests")
        if self.pi_math_limit and (self.prior is not None or len(self.replies) != 16):
            raise ValueError("The interrupted Pi calculation must preserve its 16 settled requests")
        self.request_count = len(rows)
        self.spent = settled_spend(self.source, self.request_count) if (
            self.prior or self.hermes_math_limit or self.pi_math_limit or self.sealed_math_tail
        ) else 0

    @property
    def used(self):
        return self.position == len(self.replies)

    def remaining_budget(self, budget):
        from dataclasses import replace
        return replace(budget, requests=budget.requests - self.request_count,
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
        if self.pi_math_limit and config["max_turns"] == 40:
            config["max_turns"] = 32
        if {**payload, "config": config} != self.input:
            raise ValueError("Source invocation differs from the original")
        if self.hermes_math_limit or self.pi_math_limit or self.sealed_math_tail:
            return self._bind_sealed_math_answer(out, invoke)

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

    def _verify_math_transcript(self, expected_turns):
        # Each next request must contain the previous calculation and its returned observation.
        if self.prior is not None or len(self.replies) != expected_turns:
            raise ValueError("The original arithmetic session has an unexpected request count")
        tool_name = {"hermes": "terminal", "openclaw": "exec"}[self.harness]
        for index, (_, request, response, _) in enumerate(self.replies):
            (tool,) = response["choices"][0]["message"]["tool_calls"]
            args = json.loads(tool["function"]["arguments"])
            command = args.get("command")
            if (tool["function"]["name"] != tool_name or not isinstance(command, str)
                    or not re.match(
                        r"^(?:(?:timeout (?:20|30) |cd /tmp && timeout 500 )?python3? +|cat *> */tmp/fast\.py +)",
                        command,
                    )
                    or re.search(r"(?i)https?://|/etc/|/proc/|/sys/|/home/|/new_disk|subprocess|socket|bearer|api_key", command)):
                raise ValueError("Expected only the sealed arithmetic tool request")
            if index + 1 == len(self.replies):
                continue
            following = self.replies[index + 1][1]["messages"]
            tool_result = [row for row in following if row.get("role") == "tool" and row.get("tool_call_id") == tool["id"]]
            if (len(tool_result) != 1 or any(row not in following for row in request["messages"][1:])):
                raise ValueError("The previous arithmetic observation is missing from the sealed next turn")

    def _bind_sealed_math_answer(self, out, invoke):
        first = self.replies[0][1]
        last = self.replies[-1][1]
        resumed = f"{self.invocation}-{len(self.replies) + 1:04d}"
        if self.pi_math_limit:
            from trustrsi.integrations.flashrsi.runtime.pi_replay import normalize_pi_request

            expected = normalize_pi_request(first)
            normalize = normalize_pi_request
        elif self.harness == "hermes":
            expected = hermes_request(first)

            def normalize(request):
                return hermes_request(_pin_hermes_start(request, first))
        else:
            expected = first

            def normalize(request):
                return request

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if (
                self.used or protocol != "chat" or request_id != "source-000001-0001"
                or normalize(actual) != expected
            ):
                raise ValueError("The sealed math session does not match the resumed snapshot and task")
            self.position = len(self.replies)
            messages = [*last["messages"], {"role": "user", "content":
                        r"The final tool request did not return a result. Use the earlier results to give your "
                        r"best answer in \boxed{...}. Use modular arithmetic and do not run more tools."}]
            write_json(out / f"continued-{self.harness}-sealed.json", {
                "source": str(self.source), "native_first_request": request_id, "resumed_request": resumed,
                "archived_requests": [row[3] for row in self.replies],
                "unfinished_tool_request": self.replies[-1][0], "reused_context": "sealed_tool_results",
            })
            return invoke(protocol, {**last, "messages": messages, "tool_choice": "none"}, request_id=resumed)

        return finish
