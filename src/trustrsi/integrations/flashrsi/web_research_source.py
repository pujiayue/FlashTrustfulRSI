"""Continue a public research run after a settled provider interruption."""

from collections import Counter, deque
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport, verified_http_interruption
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .web_research_receipts import bind_web_episode_replay, replay_judge, verify_web_episode


_ENDPOINT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


class WebResearchSourcePrefix:
    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        path = self.source / "manifest.json"
        original = self.original = _read(path)
        self.wide = binding.get("widesearch_source_prefix") is True
        benchmark, harness = ("widesearch", "miniagent") if self.wide else ("deepsearchqa", "openclaw")
        _require(
            digest(path) == binding["manifest_sha256"]
            and original["image"] == image and original["upstream_commit"] == upstream
            and original["source"]["name"] == benchmark
            and original["algorithm"]["name"] == "evoprompt"
            and original["harness"] == harness and original["worker"]["type"] == "llm"
            and original["model"] == "deepseek-flash" and original["runs_formal_eval"] is False
            and not original.get("invocation_prefix")
            and not (self.source / "trust/selection.json").exists()
            and _read(self.source / "status.json")["status"] == "failed",
            "Expected a sealed web research development source interruption",
        )
        for key, value in recipe.items():
            if key != "invocation_prefix":
                _require(original.get(key) == value, f"Source continuation changed {key}")
        ledgers = {
            role: ledger_status(self.source / f"provider-{role}") for role in ("chat", "judge")
        }
        failures = [
            (role, call) for role, ledger in ledgers.items() for call in ledger["calls"]
            if call["state"] != "success"
        ]
        if self.wide:
            reason = "No successful public search result in this trajectory"
            _require(not failures and _read(self.source / "status.json").get("error") == reason,
                     "Expected a completed provider reply rejected for missing retrieval")
            self.failure = {"reason": reason}
        else:
            _require(len(failures) == 1 and failures[0][0] == "chat", "Expected one provider stop before selection")
            key = failures[0][1]["call_id"]
            error = verified_http_interruption(self.source / "provider-chat/deepseek-debug.sqlite3", key, _ENDPOINT)
            _require(error["http_status"] == 402, "Expected the recorded balance interruption")
            self.failure = {"call_id": key, **error}
        self.usage = {
            "requests": sum(len(ledger["calls"]) for ledger in ledgers.values()),
            "input_tokens": sum(ledger["accounted_input"] for ledger in ledgers.values()),
            "output_tokens": sum(ledger["accounted_output"] for ledger in ledgers.values()),
        }
        self.spent = settled_spend(self.source, self.usage["requests"])
        self.ready = deque()
        self.proof = []
        self.crossover_retry = None
        self.retried_crossover = False
        self.retry_origin = binding.get("crossover_retry")
        _require(not self.retry_origin or self.wide, "A crossover retry requires sealed WideSearch evidence")

    async def recover(self):
        run = self.source
        *completed, terminal = sorted((run / "invocations").glob("source-*"))
        calls = Counter()
        self.worker_rows = {}
        for call, request, reply, *_ in settled(
            run, "chat", _ENDPOINT, witnessed_rejection=self.failure.get("call_id"), rejected_state="http_error"
        ):
            if call.startswith("source-"):
                prefix, number = call.rsplit("-", 1)
                calls[prefix] += 1
                _require(number == f"{calls[prefix]:04d}", "Noncontiguous source request")
            else:
                _require(call == f"text-worker-{len(self.worker_rows)+1:08d}", "Unexpected source role request")
                self.worker_rows[call] = request, reply
        result_digest = self._verify_terminal(terminal, calls[terminal.name])
        if result_digest:
            self.failure["terminal_result_sha256"] = result_digest
        self.worker_ids = frozenset(self.worker_rows)
        judge, judge_rows = replay_judge(settled(run, "judge", _ENDPOINT), self.original["budget"]["per_call_output"])
        bench = create_benchmark(self.original["source"])
        tasks = {task.task_id: task for split, pool in bench.load().items()
                 if split in ("train", "dev") for task in pool}
        archives = sorted((run / "trust/native/trajectories").glob("*.json"))
        worker_answers = [_read(path) for path in archives if path.name.endswith("-worker.json")]
        for raw, (request, response) in zip(worker_answers, self.worker_rows.values(), strict=True):
            _require(
                request["messages"][-1]["content"] == raw["prompt"]
                and response["choices"][0]["message"]["content"] == raw["trajectory"]["output"],
                "Native worker receipt differs from its official reply",
            )
        rows = [(path, row) for path in archives for row in _read(path).get("trajectories", ())]
        for index, (invocation, archive) in enumerate(zip(completed, rows, strict=True), 1):
            episode, witness = await verify_web_episode(
                run, bench, tasks, judge, index, invocation, archive, calls.pop(invocation.name), miniagent=self.wide)
            self.ready.append(episode)
            self.proof.append(witness)
        _require(
            not judge_rows and set(calls) <= {terminal.name},
            "Unmatched official target or judge receipts",
        )
        if self.retry_origin:
            self._prepare_crossover_retry(terminal)

    def _prepare_crossover_retry(self, terminal):
        """Retry a draft that reproduced the native operator's worked example verbatim."""
        from flashrsi.algorithms import _replies
        from flashrsi.algorithms.evoprompt._prompts import GA

        witness = self.retry_origin
        prior = Path(witness["directory"]).resolve()
        manifest_path = prior / "manifest.json"
        manifest = _read(manifest_path)
        previous = manifest["invocation_prefix"]
        expected = _read(terminal / "input.json")
        path = prior / "invocations/source-000001"
        observed = _read(path / "input.json")
        _require(
            digest(manifest_path) == witness["manifest_sha256"]
            and previous == {"directory": str(self.source), "manifest_sha256": digest(self.source / "manifest.json"),
                             "widesearch_source_prefix": True}
            and _read(prior / "status.json").get("error") == self.failure["reason"]
            and all(observed[key] == expected[key] for key in ("snapshot_id", "prompt", "environment"))
            and set((prior / "invocations").iterdir()) == {path},
            "Prior retry must witness the same rejected native child",
        )
        ledger = ledger_status(prior / "provider-chat")
        (call, _, _, _, _, checksum), = settled(prior, "chat", _ENDPOINT)
        _require(call == "source-000001-0001" and not ledger_status(prior / "provider-judge")["calls"],
                 "Expected one settled child request and no judge in the rejected retry")
        prior_result = self._verify_terminal(path, 1)
        identifier = next(reversed(self.worker_rows))
        request, response = self.worker_rows.pop(identifier)
        prompt = _replies.tagged(response["choices"][0]["message"]["content"], "prompt").strip()
        first_message = _read(path / "result.json")["document"]["native_result"]["messages"][0]
        _require(prompt and f"<prompt>{prompt}</prompt>" in GA.partition("Prompt 1: {prompt1}")[0]
                 and request["messages"][-1]["content"].startswith("[EvoPrompt: crossover]")
                 and first_message["role"] == "system" and first_message["content"].startswith(prompt),
                 "The rejected candidate must copy the operator's worked example verbatim")
        self.usage["requests"] += len(ledger["calls"])
        self.usage["input_tokens"] += ledger["accounted_input"]
        self.usage["output_tokens"] += ledger["accounted_output"]
        self.spent += settled_spend(prior, 1)
        self.crossover_retry = (identifier, request)
        self.failure.update(prior_retry=str(prior), prior_retry_request_sha256=checksum,
                            prior_retry_result_sha256=prior_result, replaced_worker_request=identifier)

    def _verify_terminal(self, terminal, successes):
        process = _read(terminal / "process.json")
        checksum = terminal / "result.json"
        result = _read(checksum)
        document = result["document"]
        exact = signature(_read(terminal / "input.json")) == result["input_sha256"] and not process["returncode"]
        if self.wide:
            native = document["native_result"]
            _require(exact and process["inference_calls"] == successes > 0
                     and native["stop_reason"] == "completed" and native["answer"].strip()
                     and all(row.get("role") != "tool" for row in native["messages"]),
                     "The terminal WideSearch trajectory must lack public tool results")
            return digest(checksum)
        failed, number = self.failure["call_id"].rsplit("-", 1)
        _require(exact and terminal.name == failed and process["inference_calls"] == int(number)
                 and process["wire_errors"] == [{"error_type": "TransportError", "calls": int(number)}]
                 and document["status"] == "error",
                 "The source target did not stop at the witnessed provider response")

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        sealed = text_worker_transport(provider, self.worker_rows, self.worker_ids)
        if self.crossover_retry is None:
            return sealed
        identifier, original = self.crossover_retry

        def invoke(protocol, body, request_id=None):
            if request_id != identifier:
                return sealed.invoke(protocol, body, request_id=request_id)
            if (self.worker_rows or self.retried_crossover or protocol != "chat"
                    or {"stream": False, "thinking": {"type": "disabled"}, **body} != original):
                raise ValueError("Native crossover does not match its rejected draft request")
            self.retried_crossover = True
            *prefix, last = body["messages"]
            feedback = ("\n\nThe previous draft copied the unrelated worked example. Generate a fresh "
                        "crossover of the actual two input prompts and preserve their task and tool requirements.")
            messages = [*prefix, {**last, "content": last["content"] + feedback}]
            return provider.invoke(protocol, {**body, "messages": messages}, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    def bind(self, runtime):
        return bind_web_episode_replay(self.ready, runtime)

    def verify_history(self, trust):
        _require(not self.ready and not self.worker_rows, "Unconsumed web research source receipts")
        _require(self.crossover_retry is None or self.retried_crossover, "Unconsumed crossover repair")
        previous = _read(self.source / "trust/events.json")
        if self.crossover_retry:
            _require(previous[-1]["kind"] == "worker", "Expected terminal native crossover event")
            previous = previous[:-1]
        _require(_read(trust / "events.json")[:len(previous)] == previous,
                 "Native web research source history changed")
        write_json(trust / "continued-prefix.json", {
            "source": str(self.source), "reused_episodes": self.proof,
            "retained_worker_requests": len(self.worker_ids) - int(self.retried_crossover),
            "replaced_failure": self.failure,
            "new_model_calls_in_replay": 0,
        })
