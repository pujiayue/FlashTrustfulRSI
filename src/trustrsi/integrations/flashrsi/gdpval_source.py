"""Resume a GDPVal crossover without repeating native submissions or rubric calls."""

from collections import defaultdict, deque
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import (
    official_provider_counts, settled, text_worker_transport, verified_invalid_chat_reply, verified_output_limits,
)
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .gdpval import GDPValWordEnvironment
from .gdpval_receipts import verify_word_record


_ENDPOINT = "https://api.deepseek.com/chat/completions"
_FINISH = (
    "\n\nUse the same two parent prompts and the same crossover task. "
    "Return exactly one complete candidate enclosed in <prompt> and </prompt>, "
    "in at most 250 words. Omit analysis and stop after the closing tag."
)


def _read(path):
    return json.loads(path.read_bytes())


class GDPValCrossoverPrefix:
    """Verify the native development prefix and retry only the clipped crossover."""

    def __init__(self, binding, recipe, image, upstream):
        run = self.source = Path(binding["directory"]).resolve()
        path = run / "manifest.json"
        original = _read(path)
        state = _read(run / "status.json")
        if (
            set(binding) != {"directory", "manifest_sha256", "gdpval_crossover_prefix"}
            or digest(path) != binding["manifest_sha256"]
            or (original["source"]["name"], original["algorithm"]["name"], original["harness"])
                != ("evoagentbench-gdpval-subset", "evoprompt", "pi")
            or original["worker"]["type"] != "llm"
            or original["scope"] != "development_only" or original["model"] != "deepseek-flash"
            or original["formal_data_used"] is not False or original["runs_formal_eval"] is not False
            or original["upstream_commit"] != upstream or original["image"] != image
            or original.get("invocation_prefix") or original.get("first_source_call") or original.get("resume_from")
            or any(original.get(key) != value for key, value in recipe.items() if key != "invocation_prefix")
            or state["status"] != "failed" or "Invalid or incomplete DeepSeek response" not in state["error"]
            or (run / "trust/selection.json").exists()
        ):
            raise ValueError("Expected a sealed GDPVal EvoPrompt crossover interruption")
        ledgers = [ledger_status(run / f"provider-{role}") for role in ("chat", "judge")]
        (failure,) = [(name, call) for name, ledger in zip(("chat", "judge"), ledgers, strict=True)
                      for call in ledger["calls"] if call["state"] != "success"]
        role, call = failure
        self.call_id = call["call_id"]
        rejected = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", self.call_id)
        if role != "chat" or call["state"] != "invalid_response" or rejected is None:
            raise ValueError("Expected an authenticated DeepSeek crossover rejection")
        error, self.request, choice = rejected
        cap = original["budget"]["per_call_output"]
        prompt = self.request["messages"][-1]["content"]
        limits = {(row["call_id"], row["max_output_tokens"])
                  for row in verified_output_limits(official_provider_counts(run))}
        if (error != "ValueError: Empty or truncated completion" or choice["finish_reason"] != "length"
                or self.request["max_tokens"] != cap or limits != {(self.call_id, cap)}
                or not prompt.startswith("[EvoPrompt: crossover]") or "</prompt>" not in prompt):
            raise ValueError("The recorded optimizer request did not end at its output limit")
        self.usage = {
            "requests": sum(len(ledger["calls"]) for ledger in ledgers),
            "input_tokens": sum(ledger["accounted_input"] for ledger in ledgers),
            "output_tokens": sum(ledger["accounted_output"] for ledger in ledgers),
        }
        self.spent = settled_spend(run, self.usage["requests"])
        self.ready, self.witnesses = deque(), []
        self.worker_replies, self.retried = {}, False
        target = defaultdict(list)
        for name, request, reply, *_ in settled(run, "chat", _ENDPOINT, witnessed_rejection=self.call_id):
            if name.startswith("source-"):
                target[name.rsplit("-", 1)[0]].append((name, reply))
            else:
                if name != f"text-worker-{len(self.worker_replies) + 1:08d}":
                    raise ValueError("Earlier native optimizer responses are not contiguous")
                self.worker_replies[name] = request, reply
        if self.call_id != f"text-worker-{len(self.worker_replies) + 1:08d}":
            raise ValueError("Crossover is not the first missing native optimizer response")
        self.worker_ids = frozenset(self.worker_replies)
        self._verify_source(original, target)

    def _verify_source(self, original, target):
        run = self.source
        benchmark = create_benchmark(original["source"])
        splits = benchmark.load()
        tasks = {task.task_id: task for split in ("train", "dev") for task in splits[split]}
        (config,) = original["environments"]
        if config["name"] != "gdpval-word-rubric":
            raise ValueError("Expected the original GDPVal scorer")
        environment = GDPValWordEnvironment(SimpleNamespace(
            config=config, native_benchmarks=(benchmark,), directory=run))
        environment.prepare(tasks.values())
        judges = {reply["id"]: (request, reply) for _, request, reply, *_ in settled(run, "judge", _ENDPOINT)}
        archives = [(p, _read(p)) for p in sorted((run / "trust/native/trajectories").glob("*.json"))]
        workers = [record for path, record in archives if path.name.endswith("-worker.json")]
        for old, (request, reply) in zip(workers[:-1], self.worker_replies.values(), strict=True):
            if (old["prompt"] != request["messages"][-1]["content"]
                    or old["trajectory"]["output"] != reply["choices"][0]["message"]["content"]):
                raise ValueError("Native optimizer record differs from the official reply")
        if (workers[-1]["trajectory"]["status"] != "error"
                or workers[-1]["prompt"] != self.request["messages"][-1]["content"]):
            raise ValueError("Original final native optimizer record changed")
        sources = [(path, record) for path, record in archives if record.get("trajectories")]
        directories = sorted((run / "invocations").iterdir())
        for folder, (path, entry) in zip(directories, sources, strict=True):
            (record,) = entry["trajectories"]
            task, snapshot = tasks[record["task"]["task_id"]], entry["snapshot_id"]
            calls = target.pop(folder.name)
            if [name for name, _ in calls] != [f"{folder.name}-{i:04d}" for i in range(1, len(calls) + 1)]:
                raise ValueError("Original GDPVal target replies are not contiguous")
            (final,) = calls[-1][1]["choices"]
            if final["finish_reason"] != "stop" or final["message"]["content"] != record["output"]:
                raise ValueError("Original GDPVal output differs from its final provider reply")
            files = verify_word_record(folder, record, task, snapshot, environment, judges, len(calls))
            (graded,) = benchmark.grade((native_adapter.records.decode(
                {key: value for key, value in record.items() if key != "task"}, task=task),))
            if graded.metrics != record["metrics"]:
                raise ValueError("Original GDPVal grade changed")
            self.ready.append((snapshot, task, graded))
            self.witnesses.append({"snapshot": snapshot, "task_id": task.task_id, "scores": graded.metrics,
                                   "files": {str(f.relative_to(run)): digest(f) for f in (path, *files)}})
        if not self.ready or target or judges:
            raise ValueError("Unmatched source task or rubric receipts")

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        sealed = text_worker_transport(provider, self.worker_replies, self.worker_ids)

        def invoke(protocol, body, request_id=None):
            if request_id != self.call_id:
                if not self.worker_replies and not self.retried:
                    raise ValueError("Resume the sealed crossover before sending a new optimizer request")
                return sealed.invoke(protocol, body, request_id=request_id)
            if (self.ready or self.worker_replies or self.retried or protocol != "chat"
                    or {"stream": False, "thinking": {"type": "disabled"}, **body} != self.request):
                raise ValueError("Native crossover differs from the archived rejected request")
            self.retried = True
            *earlier, last = body["messages"]
            messages = [*earlier, {**last, "content": last["content"] + _FINISH}]
            return provider.invoke(protocol, {**body, "messages": messages}, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    def bind(self, runtime):
        async def replay(agent, task):
            if not self.ready:
                if not self.retried:
                    raise ValueError("Resume the sealed crossover before a new source episode")
                return await runtime(agent, task)
            snapshot, expected, graded = self.ready.popleft()
            if agent.snapshot.id != snapshot or task != expected:
                raise ValueError("Original GDPVal task or selected snapshot order changed")
            return graded
        return replay

    def verify_history(self, trust):
        events = _read(self.source / "trust/events.json")
        if (self.ready or self.worker_replies or not self.retried or events[-1]["kind"] != "worker"
                or _read(trust / "events.json")[:len(events) - 1] != events[:-1]):
            raise ValueError("Original GDPVal evolution history was not fully consumed")
        write_json(trust / "continued-prefix.json", {"source": str(self.source), "reused_episodes": self.witnesses,
                   "retained_worker_requests": len(self.worker_ids), "replaced_truncated_request": self.call_id})
