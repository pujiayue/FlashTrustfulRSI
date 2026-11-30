"""Continue a verified Pi source conversation at its first missing final answer."""

from collections import defaultdict, deque
from dataclasses import dataclass, replace
import json
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json

from .runtime.pi_replay import normalize_pi_request, replay_pi_reply, sealed_pi_tool_tail


@dataclass(frozen=True)
class _Profile:
    benchmark: str
    algorithm: str
    original_turns: int
    resumed_turns: int
    final_instruction: str
    witness_file: str


_PROFILES = {
    "officeqa_pi_turn_limit": _Profile(
        "officeqa_pro", "ahe", 40, 48,
        "The lookup window has ended. Use the retrieved evidence to give your best supported "
        "answer in the required <FINAL_ANSWER> tags now.",
        "continued-officeqa-pi.json",
    ),
    "aime_pi_turn_limit": _Profile(
        "aime", "arbor", 32, 40,
        r"The calculation window has ended. Use your work so far and give your best supported "
        r"answer in the required \boxed{...} format now.",
        "continued-aime-pi.json",
    ),
}


def _read(path):
    return json.loads(path.read_bytes())


class PiTurnLimitFirstCall:
    """Keep settled tool turns before giving Pi one final-answer request."""

    invocation = "source-000001"
    prior = None

    def __init__(self, binding, recipe, image, upstream, profile_name):
        profile = _PROFILES[profile_name]
        self.profile = profile
        self.first_unbilled = f"{self.invocation}-{profile.original_turns + 1:04d}"
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        status = _read(run / "status.json")
        original = run / "invocations" / self.invocation
        if (
            set(binding) != {"directory", "manifest_sha256", profile_name}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != (profile.benchmark, profile.algorithm, "pi")
            or old["model"] != "deepseek-flash" or old["formal_data_used"] is not False
            or old["runs_formal_eval"] is not False or old["upstream_commit"] != upstream or old["image"] != image
            or old.get("first_source_call") or old.get("resume_from") or old.get("invocation_prefix")
            or (run / "trust/selection.json").exists() or set(original.parent.iterdir()) != {original}
            or status.get("status") != "failed" or status.get("error") != "Native trajectory failed: Pi reached max_turns"
            or old["target"]["max_turns"] != profile.original_turns
            or recipe["target"] != {**old["target"], "max_turns": profile.resumed_turns}
            or any(old.get(key) != value for key, value in recipe.items() if key not in ("first_source_call", "target"))
        ):
            raise ValueError("Expected the same first Pi rollout with a bounded turn allowance")
        self.inputs, process, result = (_read(original / name) for name in ("input.json", "process.json", "result.json"))
        replies = list(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
        output = result["document"]
        if (
            signature(self.inputs) != result["input_sha256"] or self.inputs["config"]["max_turns"] != profile.original_turns
            or output["status"] != "error" or output["error_message"] != "Pi reached max_turns"
            or process["returncode"] or process["wire_errors"] or process["inference_calls"] != len(replies)
            or [row[0] for row in replies] != [f"{self.invocation}-{i:04d}" for i in range(1, profile.original_turns + 1)]
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in replies)
        ):
            raise ValueError("Original Pi turn limit did not preserve its complete tool prefix")
        ledger = ledger_status(run / "provider-chat")
        self.spent = settled_spend(run, len(replies))
        self.request_count = len(replies)
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.requests = deque(replies)
        self.replayed = []
        self.continued = False
        self.witness = {"source": str(run), "archived_invocation_sha256": digest(original / "result.json"),
                        "old_max_turns": profile.original_turns, "new_max_turns": profile.resumed_turns}

    @property
    def used(self):
        return not self.requests and self.continued

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, directory, payload, invoke):
        original_config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"], "max_turns": self.profile.original_turns}
        if {**payload, "config": original_config} != self.inputs or payload["config"]["max_turns"] != self.profile.resumed_turns:
            raise ValueError("Pi continuation changed its frozen original input")

        def replay(protocol, body, request_id=None):
            if not self.requests:
                if self.continued or protocol != "chat" or request_id != self.first_unbilled:
                    raise ValueError("Expected only the first unbilled Pi request")
                self.continued = True
                messages = [*body["messages"], {"role": "user", "content":
                            self.profile.final_instruction}]
                write_json(directory / self.profile.witness_file, {
                    **self.witness, "reused_requests": self.replayed, "first_unbilled_request": request_id,
                })
                return invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)
            ident, previous, reply, _, _, checksum = self.requests[0]
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if (protocol != "chat" or request_id != ident
                    or normalize_pi_request(actual) != normalize_pi_request(previous)):
                raise ValueError(f"Pi replay changed its request at {ident}")
            decoded = replay_pi_reply(reply, previous, actual)
            self.requests.popleft()
            self.replayed.append({"call_id": ident, "sha256": checksum})
            return decoded

        return replay


class _CompletedReasoningPrefix(InvocationPrefix):
    """Reuse completed native target and editing Worker trajectories."""

    def __init__(self, run, invocations, calls):
        self.source = self.history = run
        self.pending, self.extra, self.tails = {}, {}, {}
        self.used, self.restored_turns = set(), set()
        for folder in invocations:
            names = ("input.json", "process.json", "result.json")
            inputs, process, result = (_read(folder / name) for name in names)
            receipts = calls[folder.name]
            document = result["document"]
            if (
                result["input_sha256"] != signature(inputs) or process["returncode"]
                or process.get("wire_errors") or process["inference_calls"] != len(receipts)
                or document.get("status", document.get("native_result", {}).get("stop_reason"))
                    not in ("finished", "completed")
                or receipts[-1][2]["choices"][0]["finish_reason"] != "stop"
            ):
                raise ValueError("Previous reasoning episode lacks its sealed native completion")
            self.pending[folder.name] = {name: digest(folder / name) for name in names}
        self.original_names = frozenset(self.pending)
        self.legacy_modular_contract = not any(
            _read(folder / "input.json")["prompt"].endswith(
                "The decoded evidence must still match the source. The JSON is the sole authoritative payload."
            ) for folder in invocations if folder.name.startswith("worker-")
        )

    def worker_transport(self, provider):
        return provider


class BBehPiLaterTurnLimit:
    """Preserve the original BBEH evolution prefix before completing a capped rollout."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old, status = _read(manifest), _read(run / "status.json")
        if (
            set(binding) != {"directory", "manifest_sha256", "bbeh_pi_later_limit"}
            or digest(manifest) != binding["manifest_sha256"] or old["algorithm"]["name"] != "darwinx"
            or old["source"]["name"] != "bbeh" or old["harness"] != "pi" or old["worker"]["type"] != "miniagent"
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["upstream_commit"] != upstream or old["image"] != image
            or old.get("first_source_call") or old.get("resume_from") or old.get("invocation_prefix") or old.get("environments")
            or (run / "trust/selection.json").exists()
            or status["status"] != "failed" or status["error"] != "Native trajectory failed: Pi reached max_turns"
            or old["target"]["max_turns"] != 28
            or any(old.get(key) != value for key, value in recipe.items() if key != "first_source_call")
        ):
            raise ValueError("Expected the sealed BBEH development run stopped at the original Pi turn limit")
        self.invocation = "source-000005"
        folder = run / "invocations" / self.invocation
        expected = {f"source-{idx:06d}" for idx in range(1, 6)} | {"worker-000001"}
        all_calls = tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
        grouped = defaultdict(list)
        for row in all_calls:
            name, ordinal = row[0].rsplit("-", 1)
            if ordinal != f"{len(grouped[name]) + 1:04d}":
                raise ValueError("Original BBEH requests must be contiguous")
            grouped[name].append(row)
        folders = sorted(folder.parent.iterdir())
        if {f.name for f in folders} != expected or set(grouped) != expected:
            raise ValueError("Unexpected native BBEH invocation prefix")
        self.prior = _CompletedReasoningPrefix(run, [f for f in folders if f != folder], grouped)
        self.inputs, process, result = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
        document = result["document"]
        calls = grouped[self.invocation]
        if (
            result["input_sha256"] != signature(self.inputs) or process["returncode"] or process["wire_errors"]
            or process["inference_calls"] != len(calls) or len(calls) != 28
            or document["status"] != "error" or document["error_message"] != "Pi reached max_turns"
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in calls)
        ):
            raise ValueError("The BBEH turn limit did not preserve the original tool prefix")
        self.first, last = calls[0][1], calls[-1][1]
        self.final = {**last, "tool_choice": "none", "messages": [
            *last["messages"], *sealed_pi_tool_tail(document, calls[-1][2]),
            {"role": "user", "content": "Give the final answer in the format requested by the problem now. "
                                       "Use the recorded work and finish without calling any more tools."},
        ]}
        self.first_missing = f"{self.invocation}-0029"
        self.seal = {"source": str(run), "sealed_native_result": digest(folder / "result.json"),
                     "first_missing": self.first_missing,
                     "source_requests": [{"call_id": row[0], "sha256": row[5]} for row in calls]}
        self.used = False
        self.request_count = len(all_calls)
        self.input_tokens = sum(row[3] for row in all_calls)
        self.output_tokens = sum(row[4] for row in all_calls)
        self.spent = settled_spend(run, self.request_count)

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, directory, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if directory.name != self.invocation or self.prior.pending or {**payload, "config": config} != self.inputs:
            raise ValueError("BBEH resumed a different task or candidate snapshot")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if (self.used or protocol != "chat" or request_id != f"{self.invocation}-0001"
                    or normalize_pi_request(actual) != normalize_pi_request(self.first)):
                raise ValueError("The resumed Pi request differs from its original source input")
            self.used = True
            write_json(directory / "continued-bbeh-pi.json", self.seal)
            return invoke(protocol, self.final, request_id=self.first_missing)

        return finish
