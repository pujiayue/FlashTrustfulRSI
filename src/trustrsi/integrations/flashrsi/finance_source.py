"""Resume a strict EvoPath policy submission from earlier native source evidence."""

from collections import defaultdict, deque
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.benchmarks.evopath_finance import POLICIES
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json


_CHAT = "https://api.deepseek.com/chat/completions"
_INSTRUCTION = "Return a single allowed policy name and stop immediately. Do not append a note or explanation."


def _read(path):
    return json.loads(path.read_bytes())


class FinanceSubmissionPrefix:
    """Replay original native grades and optimizer replies before the missing submission."""

    replay_worker_invocations = False

    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        original = _read(manifest)
        state = _read(run / "status.json")
        if (set(binding) != {"directory", "manifest_sha256", "finance_submission_prefix"}
                or digest(manifest) != binding["manifest_sha256"]
                or (original["source"]["name"], original["algorithm"]["name"], original["harness"])
                != ("evopath-finance-subset", "evoprompt", "miniagent")
                or original["worker"]["type"] != "llm" or original["image"] != image
                or original["upstream_commit"] != upstream or original["model"] != "deepseek-flash"
                or original["runs_formal_eval"] or original.get("invocation_prefix") or original.get("resume_from")
                or (run / "trust/selection.json").exists() or state["status"] != "failed"
                or state["error"] != "Native agent did not return one valid bounded finance policy"
                or any(original.get(k) != v for k, v in recipe.items() if k not in ("job_id", "invocation_prefix"))):
            raise ValueError("Expected a sealed native finance policy-format rejection")
        benchmark = create_benchmark(original["source"])
        tasks = {task.task_id: task for role, rows in benchmark.load().items()
                 if role in ("train", "dev") for task in rows}
        groups = defaultdict(list)
        self.worker = {}
        for name, request, reply, _, _, checksum in settled(run, "chat", _CHAT):
            if name.startswith("text-worker-"):
                self.worker[name] = (request, reply)
            else:
                groups[name.rsplit("-", 1)[0]].append((name, request, reply, checksum))
        self.worker_count = len(self.worker)
        self.worker_ids = frozenset(self.worker)
        invocations = sorted((run / "invocations").iterdir())
        traces = [(path, row) for path in sorted((run / "trust/native/trajectories").glob("*.json"))
                  for row in _read(path).get("trajectories", ())]
        stopped = invocations.pop()
        self.ready, self.proofs = deque(), []
        for invocation, (trace, row) in zip(invocations, traces, strict=True):
            task = tasks[row["task"]["task_id"]]
            inputs, record, files = self._submission(invocation, groups.pop(invocation.name))
            leading, *messages = row["messages"]
            policy, simulator = messages[-2:]
            if (not inputs["prompt"].startswith(task.question + "\n") or row["status"] != "finished"
                    or leading["snapshot_id"] != inputs["snapshot_id"] or messages[:-2] != record["messages"]
                    or policy["type"] != "FinancePolicySelection" or policy["raw_output"] != record["answer"]
                    or policy["policy"] != row["output"] or row["task"] != native_adapter.records.task_record(task)):
                raise ValueError("Archived finance execution differs from the native submission")
            replay = native_adapter.records.decode(
                {**{k: v for k, v in row.items() if k != "task"}, "messages": messages}, task=task)
            graded, = benchmark.grade((replay,))
            if graded.metrics != row["metrics"] or dict(graded.messages[-1]) != simulator:
                raise ValueError("Independent finance simulator grade did not reproduce")
            self.proofs.append({"task_id": task.task_id, "scores": dict(graded.metrics),
                                "witnesses": {str(p.relative_to(run)): digest(p) for p in (*files, trace)}})
            self.ready.append((inputs["snapshot_id"], task, graded))
        entries = groups.pop(stopped.name)
        ident, self.request, response, checksum = entries[0]
        inputs, native, files = self._submission(stopped, entries)
        if (groups or not self.ready or len(entries) != 1
                or native["answer"].strip().splitlines()[-1].strip().casefold() in POLICIES
                or response["choices"][0]["message"]["content"] != native["answer"]):
            raise ValueError("Expected only the final rejected finance submission")
        self.stopped_snapshot = inputs["snapshot_id"]
        self.stopped_task, = [task for task in tasks.values() if inputs["prompt"].startswith(task.question + "\n")]
        self.failure = {"call_id": ident, "request_sha256": checksum,
                        "witnesses": {str(p.relative_to(run)): digest(p) for p in files}}
        ledger = ledger_status(run / "provider-chat")
        self.usage = {"requests": len(ledger["calls"]), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(run, self.usage["requests"])
        self.retrying = self.retried = False

    @staticmethod
    def _submission(invocation, entries):
        files = tuple(invocation / n for n in ("input.json", "process.json", "result.json"))
        inputs, process, result = map(_read, files)
        native = result["document"]["native_result"]
        if (signature(inputs) != result["input_sha256"] or inputs["editing"] or process["returncode"]
                or process.get("wire_errors") or process["inference_calls"] != len(entries)
                or [row[0] for row in entries] != [f"{invocation.name}-{i:04d}" for i in range(1, len(entries) + 1)]
                or native["stop_reason"] != "completed"):
            raise ValueError("Native finance invocation does not match its settled requests")
        return inputs, native, files

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        worker = text_worker_transport(provider, self.worker, self.worker_ids)

        def invoke(protocol, body, request_id=None):
            if not self.retrying:
                return worker.invoke(protocol, body, request_id=request_id)
            request = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.retried or self.worker or request != self.request or protocol != "chat":
                raise ValueError("The retried finance submission differs from the original model request")
            self.retried = True
            messages = [*body["messages"], {"role": "user", "content": _INSTRUCTION}]
            return provider.invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    def bind(self, runtime):
        async def run(agent, task):
            if self.ready:
                snapshot, expected, observed = self.ready.popleft()
                if snapshot != agent.snapshot.id or task != expected:
                    raise ValueError("Native finance source order or snapshot changed")
                return observed
            if self.retried:
                return await runtime(agent, task)
            if task != self.stopped_task or agent.snapshot.id != self.stopped_snapshot:
                raise ValueError("Expected the original rejected finance task and snapshot")
            self.retrying = True
            try:
                return await runtime(agent, task)
            finally:
                self.retrying = False

        return run

    def verify_history(self, trust):
        original = _read(self.source / "trust/events.json")
        if self.ready or self.worker or not self.retried or _read(trust / "events.json")[:len(original)] != original:
            raise ValueError("Native finance continuation changed previously verified history")
        write_json(trust / "continued-finance-submission.json", {
            "source": str(self.source), "source_episodes": self.proofs,
            "reused_worker_replies": self.worker_count, "interrupted_submission": self.failure,
            "format_instruction": _INSTRUCTION,
        })
