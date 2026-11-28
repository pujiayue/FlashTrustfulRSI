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
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .runtime.role_relay import role_relay
from .web_research import deep_grade


_ENDPOINT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _no_new_inference(*args, **kwargs):
    raise ValueError("Only the archived judge response is available during source verification")


class DeepSearchSourcePrefix:
    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        path = self.source / "manifest.json"
        original = self.original = _read(path)
        _require(
            digest(path) == binding["manifest_sha256"]
            and original["image"] == image and original["upstream_commit"] == upstream
            and original["source"]["name"] == "deepsearchqa"
            and original["algorithm"]["name"] == "evoprompt"
            and original["harness"] == "openclaw" and original["worker"]["type"] == "llm"
            and original["model"] == "deepseek-flash" and original["runs_formal_eval"] is False
            and not original.get("invocation_prefix")
            and not (self.source / "trust/selection.json").exists()
            and _read(self.source / "status.json")["status"] == "failed",
            "Expected a sealed DeepSearchQA development source interruption",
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

    async def recover(self):
        run = self.source
        *completed, terminal = sorted((run / "invocations").glob("source-*"))
        failed, number = self.failure["call_id"].rsplit("-", 1)
        process = _read(terminal / "process.json")
        result = _read(terminal / "result.json")
        _require(
            terminal.name == failed and signature(_read(terminal / "input.json")) == result["input_sha256"]
            and process["returncode"] == 0 and process["inference_calls"] == int(number)
            and process["wire_errors"] == [{"error_type": "TransportError", "calls": int(number)}]
            and result["document"]["status"] == "error",
            "The source target did not stop at the witnessed provider response",
        )
        calls = Counter()
        self.worker_rows = {}
        for call, request, reply, *_ in settled(
            run, "chat", _ENDPOINT, witnessed_rejection=self.failure["call_id"], rejected_state="http_error"
        ):
            if call.startswith("source-"):
                prefix, number = call.rsplit("-", 1)
                calls[prefix] += 1
                _require(number == f"{calls[prefix]:04d}", "Noncontiguous source request")
            else:
                _require(call == f"text-worker-{len(self.worker_rows)+1:08d}", "Unexpected source role request")
                self.worker_rows[call] = request, reply
        self.worker_ids = frozenset(self.worker_rows)
        judge_rows = {call: (q, a) for call, q, a, *_ in settled(run, "judge", _ENDPOINT)}
        judge = text_worker_transport(
            SimpleNamespace(budget=SimpleNamespace(per_call_output=self.original["budget"]["per_call_output"]),
                            invoke=_no_new_inference),
            judge_rows, frozenset(judge_rows),
        )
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
            await self._verify_episode(bench, tasks, judge, index, invocation, archive, calls.pop(invocation.name))
        _require(
            not judge_rows and set(calls) <= {terminal.name},
            "Unmatched official target or judge receipts",
        )

    async def _verify_episode(self, benchmark, tasks, judge, index, invocation, archive, calls):
        trace, row = archive
        files = tuple(invocation / name for name in ("input.json", "process.json", "result.json"))
        inputs, process, result = map(_read, files)
        document = result["document"]
        task = tasks[row["task"]["task_id"]]
        snapshot = inputs["snapshot_id"]
        retrieval, event = row["messages"][-2:]
        _require(
            signature(inputs) == result["input_sha256"] and not process["returncode"]
            and not process["wire_errors"] and process["inference_calls"] == calls > 0
            and inputs.get("original_prompt", inputs["prompt"]) == task.question
            and snapshot == row["messages"][0]["snapshot_id"]
            and document["status"] == row["status"] == "finished" and document["output"] == row["output"]
            and document["messages"] == row["messages"][1:-2]
            and retrieval["type"] == "PublicWebRetrieval"
            and any(operation["result"].get("matches") for operation in retrieval["operations"]),
            "Archived DeepSearchQA episode differs from its native target or retrieval result",
        )
        with role_relay({"judge": judge}, f"deepsearchqa-{index}") as (roles, used, errors):
            llm = {key: roles["judge"][key] for key in ("model_name", "api_key", "base_url")}
            checked, usage = await deep_grade(
                benchmark, task, document["output"], {"llm": llm, "timeout": 120, "max_retries": 0},
            )
        _require(
            used["judge"] == 1 and not errors and row["usage"]["benchmark_judge"] == usage
            and event == {**checked, "judge_calls": 1, "judge_model": "deepseek-flash",
                          "task_id": task.task_id, "task_checksum": task.metadata["task_checksum"],
                          "snapshot_id": snapshot},
            "The independent DeepSearchQA verdict changed during offline replay",
        )
        trajectory = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
        graded, = benchmark.grade((trajectory,))
        _require(graded.metrics == row["metrics"], "DeepSearchQA score did not reproduce")
        self.ready.append((snapshot, task, graded))
        self.proof.append({"task_id": task.task_id, "scores": row["metrics"],
                           "witnesses": {str(path.relative_to(self.source)): digest(path) for path in (*files, trace)}})

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_rows, self.worker_ids)

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                return await runtime(agent, task)
            snapshot, expected, trajectory = self.ready.popleft()
            _require(agent.snapshot.id == snapshot and task == expected,
                     "Native DeepSearchQA execution diverged from its sealed source prefix")
            return trajectory
        return run

    def verify_history(self, trust):
        _require(not self.ready and not self.worker_rows, "Unconsumed DeepSearchQA source receipts")
        previous = _read(self.source / "trust/events.json")
        _require(_read(trust / "events.json")[:len(previous)] == previous,
                 "Native DeepSearchQA source history changed")
        write_json(trust / "continued-prefix.json", {
            "source": str(self.source), "reused_episodes": self.proof,
            "retained_worker_requests": len(self.worker_ids), "replaced_failure": self.failure,
            "new_model_calls_in_replay": 0,
        })
