"""Continue an Arbor math rollout after a single native Pi tool timed out."""

from collections import Counter
from dataclasses import replace
import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json

from .runtime.pi_replay import normalize_pi_request, replay_pi_reply


_CHAT = "https://api.deepseek.com/chat/completions"
_TERMINAL = "source-000004"
_FIRST = "source-000001"


def _read(path):
    return json.loads(path.read_bytes())


class _PriorInvocations(InvocationPrefix):
    def __init__(self, run, calls, cpu_limit):
        self.source = self.history = run
        self.cpu_limit = cpu_limit
        self.pending = {}
        self.extra, self.tails = {}, {}
        self.used, self.restored_turns = set(), set()
        expected = {f"source-{i:06d}" for i in range(1, 4)} | {f"worker-{i:06d}" for i in range(1, 5)}
        found = {p.name for p in (run / "invocations").iterdir()}
        if found != expected | {_TERMINAL} or set(calls) != found:
            raise ValueError("Unexpected Arbor source or worker receipt sequence")
        for name in sorted(expected):
            path = run / "invocations" / name
            files = ("input.json", "process.json", "result.json")
            inputs, process, result = (_read(path / filename) for filename in files)
            if (signature(inputs) != result["input_sha256"] or process["returncode"]
                    or process.get("wire_errors") or process["inference_calls"] != calls[name]):
                raise ValueError(f"Incomplete original Arbor evidence for {name}")
            self.pending[name] = {filename: digest(path / filename) for filename in files}

    def take(self, output, payload):
        if output.name in self.pending and output.name.startswith("source-"):
            config = dict(payload["config"])
            if config.pop("_trust_process_cpu_seconds", None) != self.cpu_limit:
                raise ValueError("Unexpected calculation limit on an archived Pi invocation")
            payload = {**payload, "config": config}
        return super().take(output, payload)

    def worker_transport(self, provider):
        return provider


class AimePiDeadlineSource:
    """Reuse completed phases and settled calls before permitting another answer."""

    invocation = _TERMINAL

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        previous = old.get("first_source_call", {})
        status = _read(run / "status.json")
        old_target = old["target"]
        self.cpu_limit = recipe["target"].get("process_cpu_seconds")
        if (
            set(binding) != {"directory", "manifest_sha256", "aime_pi_cpu_deadline"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("aime", "arbor", "pi")
            or old["scope"] != "development_only" or old["runs_formal_eval"] or old["formal_data_used"]
            or old["model"] != "deepseek-flash" or old["image"] != image or old["upstream_commit"] != upstream
            or old.get("environments") or old_target["max_turns"] != 40 or "process_cpu_seconds" in old_target
            or type(self.cpu_limit) is not int or not 1 <= self.cpu_limit <= 60
            or recipe["target"] != {**old_target, "process_cpu_seconds": self.cpu_limit}
            or any(old.get(k) != v for k, v in recipe.items() if k not in ("first_source_call", "target"))
            or not previous.get("aime_pi_turn_limit") or (run / "trust/selection.json").exists()
            or status["status"] != "failed" or status["error"] != "Container runtime deadline exceeded"
        ):
            raise ValueError("Expected the sealed Arbor Pi timeout plus a bounded process CPU allowance")
        terminal = run / "invocations" / self.invocation
        if set(terminal.iterdir()) != {terminal / "input.json"}:
            raise ValueError("The terminal Pi invocation must be unfinished")
        prev_run = Path(previous["directory"]).resolve()
        if digest(prev_run / "manifest.json") != previous["manifest_sha256"]:
            raise ValueError("The first Pi source manifest changed")
        before = list(settled(prev_run, "chat", _CHAT))
        current = list(settled(run, "chat", _CHAT))
        opening = run / "invocations" / _FIRST / "continued-aime-pi.json"
        witness = _read(opening)
        if (Path(witness["source"]).resolve() != prev_run or len(before) != 32
                or witness["reused_requests"] != [{"call_id": row[0], "sha256": row[5]} for row in before]
                or witness["first_unbilled_request"] != f"{_FIRST}-0033"
                or digest(prev_run / "invocations" / _FIRST / "result.json") != witness["archived_invocation_sha256"]
                or not any(row[0] == witness["first_unbilled_request"] for row in current)):
            raise ValueError("The original 32-tool prefix and its continuation no longer match")
        roles = Counter(row[0].rsplit("-", 1)[0] for row in (*before, *current))
        self.prior = _PriorInvocations(run, roles, self.cpu_limit)
        self.requests = [row for row in current if row[0].startswith(self.invocation + "-")]
        expected = [f"{self.invocation}-{i:04d}" for i in range(1, 19)]
        if ([row[0] for row in self.requests] != expected
                or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in self.requests)):
            raise ValueError("The terminal Pi transcript must contain its 18 settled tool requests")
        self.inputs = _read(terminal / "input.json")
        self.witness = {"source": str(run), "earlier_source": str(prev_run),
                        "input_sha256": digest(terminal / "input.json"),
                        "earlier_continuation_sha256": digest(opening), "process_cpu_seconds": self.cpu_limit}
        self.request_count = len(before) + len(current)
        self.input_tokens = sum(row[3] for row in (*before, *current))
        self.output_tokens = sum(row[4] for row in (*before, *current))
        self.spent = settled_spend(run, len(current)) + settled_spend(prev_run, len(before))
        self.replayed = []
        self.continued = False

    @property
    def used(self):
        return len(self.replayed) == len(self.requests) and self.continued

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, directory, payload, invoke):
        config = dict(payload["config"])
        if config.pop("_trust_process_cpu_seconds", None) != self.cpu_limit or self.prior.pending:
            raise ValueError("Run all archived phases before continuing the capped calculation")
        config["source_dir"] = self.inputs["config"]["source_dir"]
        if {**payload, "config": config} != self.inputs:
            raise ValueError("The timed-out Pi invocation changed its original input")

        def chat(protocol, body, request_id=None):
            if len(self.replayed) == len(self.requests):
                if self.continued or protocol != "chat" or request_id != f"{self.invocation}-0019":
                    raise ValueError("Expected the first unbilled Pi answer after the capped calculation")
                self.continued = True
                messages = [*body["messages"], {"role": "user", "content":
                            r"Use your work so far and return your best answer in \boxed{...}. "
                            "Use modular arithmetic instead of expanding large integers. Do not run more tools."}]
                write_json(directory / "continued-aime-pi-deadline.json", {
                    **self.witness, "reused_requests": self.replayed, "first_unbilled_request": request_id,
                })
                return invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)
            ident, previous, reply, _, _, checksum = self.requests[len(self.replayed)]
            current = {"thinking": {"type": "disabled"}, "stream": False, **body}
            if "max_completion_tokens" in current:
                current["max_tokens"] = current.pop("max_completion_tokens")
            if protocol != "chat" or request_id != ident or normalize_pi_request(current) != normalize_pi_request(previous):
                raise ValueError(f"The capped Pi calculation changed before {ident}")
            answer = replay_pi_reply(reply, previous, current)
            self.replayed.append({"call_id": ident, "sha256": checksum})
            return answer

        return chat
