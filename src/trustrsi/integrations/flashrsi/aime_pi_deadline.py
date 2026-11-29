"""Resume sealed AIME source rollouts on Pi without repeating official model calls."""

from collections import Counter
from dataclasses import replace
import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.evidence.worker_path import SkillPathFeedback
from trustrsi.provider import write_json

from .runtime.pi_replay import normalize_pi_request, replay_pi_reply, sealed_pi_tool_tail


_CHAT = "https://api.deepseek.com/chat/completions"
_TERMINAL = "source-000004"
_FIRST = "source-000001"


def _read(path):
    return json.loads(path.read_bytes())


class _PriorInvocations(InvocationPrefix):
    def __init__(self, run, calls, cpu_limit, *, expected=None, interrupted=_TERMINAL, turn_change=None):
        self.source = self.history = run
        self.cpu_limit = cpu_limit
        self.turn_change = turn_change
        self.pending = {}
        self.extra, self.tails = {}, {}
        self.used, self.restored_turns = set(), set()
        if expected is None:
            expected = {f"source-{i:06d}" for i in range(1, 4)} | {f"worker-{i:06d}" for i in range(1, 5)}
        found = {p.name for p in (run / "invocations").iterdir()}
        if found != expected | {interrupted} or set(calls) != found:
            raise ValueError("Unexpected AIME source or worker receipt sequence")
        for name in sorted(expected):
            path = run / "invocations" / name
            files = ("input.json", "process.json", "result.json")
            inputs, process, result = (_read(path / filename) for filename in files)
            if (signature(inputs) != result["input_sha256"] or process["returncode"]
                    or process.get("wire_errors") or process["inference_calls"] != calls[name]):
                raise ValueError(f"Incomplete original AIME evidence for {name}")
            self.pending[name] = {filename: digest(path / filename) for filename in files}

    def take(self, output, payload):
        if output.name in self.pending and output.name.startswith("source-") and output.name not in self.extra:
            config = dict(payload["config"])
            if config.pop("_trust_process_cpu_seconds", None) != self.cpu_limit:
                raise ValueError("Unexpected calculation limit on an archived Pi invocation")
            if self.turn_change is not None:
                previous, resumed = self.turn_change
                if config.get("max_turns") != resumed:
                    raise ValueError("Unexpected Pi turn limit on an archived invocation")
                config["max_turns"] = previous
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


class AimePiLaterTurnLimit:
    """Complete the sealed math conversation after two finished source invocations."""

    invocation = "source-000003"
    archived_turn_limit = 32
    _LEDGER_PHASES = {
        "darwinx": {"source-000001": 13, "source-000002": 1, "worker-000001": 23},
        "skillopt": {"source-000001": 2, "source-000002": 4},
    }

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        status = _read(run / "status.json")
        target = old["target"]
        self.cpu_limit = recipe["target"].get("process_cpu_seconds")
        phases = self._LEDGER_PHASES.get(old["algorithm"]["name"])
        if (
            set(binding) != {"directory", "manifest_sha256", "aime_pi_later_limit"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["harness"], old["model"]) != ("aime", "pi", "deepseek-flash")
            or phases is None or old["image"] != image or old["upstream_commit"] != upstream
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old.get("environments") or old.get("first_source_call") or old.get("invocation_prefix")
            or (run / "trust/selection.json").exists() or status["status"] != "failed"
            or status["error"] != "Native trajectory failed: Pi reached max_turns"
            or target["max_turns"] != 32 or type(self.cpu_limit) is not int or not 1 <= self.cpu_limit <= 60
            or recipe["target"] != {**target, "max_turns": 40, "process_cpu_seconds": self.cpu_limit}
            or any(old.get(key) != value for key, value in recipe.items() if key not in ("first_source_call", "target"))
        ):
            raise ValueError("Expected the same later Pi AIME rollout with bounded calculation and turn limits")
        original = run / "invocations" / self.invocation
        self.inputs = _read(original / "input.json")
        result = _read(original / "result.json")
        process = _read(original / "process.json")
        doc = result["document"]
        receipts = list(settled(run, "chat", _CHAT))
        counts = Counter(row[0].rsplit("-", 1)[0] for row in receipts)
        recent = [row for row in receipts if row[0].startswith(self.invocation + "-")]
        if (
            counts != {**phases, self.invocation: 32} or process["returncode"] or process["wire_errors"]
            or process["inference_calls"] != 32 or signature(self.inputs) != result["input_sha256"]
            or (doc["status"], doc["error_message"]) != ("error", "Pi reached max_turns")
            or [row[0] for row in recent] != [f"{self.invocation}-{i:04d}" for i in range(1, 33)]
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in recent)
        ):
            raise ValueError("The original Pi tool-limited transcript is incomplete")
        self.first, self.last = recent[0][1], recent[-1][1]
        self.tail = sealed_pi_tool_tail(doc, recent[-1][2])
        self.prior = _PriorInvocations(run, counts, self.cpu_limit, expected=set(phases),
                                       interrupted=self.invocation, turn_change=(32, 40))
        self.source = run
        self.archived = [{"call_id": row[0], "sha256": row[5]} for row in recent]
        self.native_result_sha256 = digest(original / "result.json")
        self.request_count = len(receipts)
        self.input_tokens = sum(row[3] for row in receipts)
        self.output_tokens = sum(row[4] for row in receipts)
        self.spent = settled_spend(run, self.request_count)
        self.used = False

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def answer_request(self):
        messages = [*self.last["messages"], *self.tail, {"role": "user", "content":
                    r"Use the available results to give your best answer in \boxed{...}. "
                    "Do not run any more tools."}]
        return {**self.last, "messages": messages, "tool_choice": "none"}

    def bind(self, directory, payload, invoke):
        config = dict(payload["config"])
        cpu_key = "_trust_process_cpu_seconds"
        if config.get(cpu_key) != self.cpu_limit or config["max_turns"] != 40:
            raise ValueError("Expected the bounded continuation limits")
        if cpu_key not in self.inputs["config"]:
            del config[cpu_key]
        config.update(source_dir=self.inputs["config"]["source_dir"], max_turns=self.archived_turn_limit)
        if self.prior.pending or {**payload, "config": config} != self.inputs:
            raise ValueError("Finish the original source and worker phases before reopening the sealed answer")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if (self.used or protocol != "chat" or request_id != f"{self.invocation}-0001"
                    or normalize_pi_request(actual) != normalize_pi_request(self.first)):
                raise ValueError("The resumed native Pi math task or snapshot changed")
            self.used = True
            resumed = f"{self.invocation}-{len(self.archived) + 1:04d}"
            write_json(directory / "continued-aime-pi-later-limit.json", {
                "source": str(self.source), "first_missing_request": resumed, "native_first_request": request_id,
                "prior_tool_requests": self.archived, "sealed_native_tool_result": self.native_result_sha256,
            })
            return invoke(protocol, self.answer_request(), request_id=resumed)

        return finish


class AimePiSkillPathContinuation:
    """Reuse the completed source continuation and retry only its rejected skill patch."""

    invocation = None

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        status = _read(run / "status.json")
        if (
            set(binding) != {"directory", "manifest_sha256", "aime_pi_skill_path"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("aime", "skillopt", "pi")
            or not old["first_source_call"].get("aime_pi_later_limit") or old["formal_data_used"]
            or old["runs_formal_eval"] or old["scope"] != "development_only"
            or old["model"] != "deepseek-flash" or old["upstream_commit"] != upstream or old["image"] != image
            or (run / "trust/selection.json").exists() or status["status"] != "failed"
            or status["error_type"] != "ValueError"
            or any(old.get(key) != value for key, value in recipe.items() if key != "first_source_call")
        ):
            raise ValueError("Expected one sealed SkillOpt path rejection after its AIME source continuation")
        previous = AimePiLaterTurnLimit(old["first_source_call"], recipe, image, upstream)
        name = previous.invocation
        self.prior = previous.prior
        receipts = list(settled(run, "chat", _CHAT))
        source, *workers = receipts
        folder = run / "invocations" / name
        inputs, process, result = (_read(folder / f) for f in ("input.json", "process.json", "result.json"))
        witness = _read(folder / "continued-aime-pi-later-limit.json")
        choice, = source[2]["choices"]
        if (
            source[:2] != (f"{name}-0033", previous.answer_request())
            or [row[0] for row in workers] != [f"text-worker-{i:08d}" for i in range(1, 4)]
            or witness["prior_tool_requests"] != previous.archived
            or witness["sealed_native_tool_result"] != previous.native_result_sha256
            or witness["first_missing_request"] != source[0]
            or signature(inputs) != result["input_sha256"] or process["returncode"] or process["wire_errors"]
            or process["inference_calls"] != 1 or choice["finish_reason"] != "stop"
            or result["document"]["status"] != "finished"
            or result["document"]["output"].strip() != choice["message"]["content"].strip()
        ):
            raise ValueError("The resumed AIME source and its original worker calls do not agree")
        self.prior.extra[name] = run
        self.prior.pending[name] = {f: digest(folder / f) for f in ("input.json", "process.json", "result.json")}
        self.prior.history = run
        self.prior.path_feedback = SkillPathFeedback(
            run, status["error"], _read(run / "trust/initial.json")["component_rules"]["skill"],
        )
        self.request_count = previous.request_count + len(receipts)
        self.input_tokens = previous.input_tokens + sum(row[3] for row in receipts)
        self.output_tokens = previous.output_tokens + sum(row[4] for row in receipts)
        self.spent = previous.spent + settled_spend(run, len(receipts))

    @property
    def used(self):
        return self.prior.path_feedback.corrected

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)


class AimePiSecondTurnLimit(AimePiLaterTurnLimit):
    """Retain DarwinX's completed first continuation and resume its later candidate."""

    invocation = "source-000005"
    archived_turn_limit = 40

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        status = _read(run / "status.json")
        if (
            set(binding) != {"directory", "manifest_sha256", "aime_pi_second_limit"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("aime", "darwinx", "pi")
            or not old["first_source_call"].get("aime_pi_later_limit")
            or old["formal_data_used"] or old["runs_formal_eval"] or old["scope"] != "development_only"
            or old["model"] != "deepseek-flash" or old["upstream_commit"] != upstream or old["image"] != image
            or (run / "trust/selection.json").exists() or status["status"] != "failed"
            or status["error"] != "Native trajectory failed: Pi reached max_turns"
            or any(old.get(key) != value for key, value in recipe.items() if key != "first_source_call")
        ):
            raise ValueError("Expected the same sealed DarwinX recipe interrupted after the first continuation")
        previous = AimePiLaterTurnLimit(old["first_source_call"], recipe, image, upstream)
        self.prior = previous.prior
        self.cpu_limit = previous.cpu_limit
        folders = run / "invocations"
        for name, hashes in self.prior.pending.items():
            witness = _read(folders / name / "reused.json")
            if witness["hashes"] != hashes or Path(witness["source"]).resolve() != self.prior.original_location(name)[1]:
                raise ValueError(f"The intermediate run changed the archived DarwinX invocation {name}")
        receipts = list(settled(run, "chat", _CHAT))
        original, *later = receipts
        witness = _read(folders / previous.invocation / "continued-aime-pi-later-limit.json")
        if (original[:2] != (f"{previous.invocation}-0033", previous.answer_request())
                or witness["prior_tool_requests"] != previous.archived
                or witness["sealed_native_tool_result"] != previous.native_result_sha256
                or witness["first_missing_request"] != original[0]):
            raise ValueError("The previous DarwinX continuation did not answer its sealed source")
        if [r[0] for r in later] != [
            "source-000004-0001", "source-000004-0002",
            *(f"{self.invocation}-{i:04d}" for i in range(1, 41)),
        ]:
            raise ValueError("Unexpected native call sequence after continuing DarwinX")
        for name, calls in ((previous.invocation, [original]), ("source-000004", later[:2])):
            folder = folders / name
            inputs, process, result = (_read(folder / n) for n in ("input.json", "process.json", "result.json"))
            choice, = calls[-1][2]["choices"]
            if (signature(inputs) != result["input_sha256"] or process["returncode"] or process["wire_errors"]
                    or result["document"]["status"] != "finished" or process["inference_calls"] != len(calls)
                    or choice["finish_reason"] != "stop"
                    or result["document"]["output"].strip() != choice["message"]["content"].strip()):
                raise ValueError(f"Expected a settled DarwinX source outcome for {name}")
            self.prior.extra[name] = run
            self.prior.pending[name] = {n: digest(folder / n) for n in ("input.json", "process.json", "result.json")}
        self.prior.history = run
        folder = folders / self.invocation
        self.inputs, process, result = (_read(folder / n) for n in ("input.json", "process.json", "result.json"))
        tools = later[2:]
        if (signature(self.inputs) != result["input_sha256"] or process["returncode"] or process["wire_errors"]
                or process["inference_calls"] != 40 or result["document"]["error_message"] != "Pi reached max_turns"
                or any(r[2]["choices"][0]["finish_reason"] != "tool_calls" for r in tools)):
            raise ValueError("Missing the second interrupted DarwinX tool conversation")
        self.source = run
        self.first, self.last = tools[0][1], tools[-1][1]
        self.tail = sealed_pi_tool_tail(result["document"], tools[-1][2])
        self.archived = [{"call_id": row[0], "sha256": row[5]} for row in tools]
        self.native_result_sha256 = digest(folder / "result.json")
        self.request_count = previous.request_count + len(receipts)
        self.input_tokens = previous.input_tokens + sum(row[3] for row in receipts)
        self.output_tokens = previous.output_tokens + sum(row[4] for row in receipts)
        self.spent = previous.spent + settled_spend(run, len(receipts))
        self.used = False
