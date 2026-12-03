"""Continue one development WorkBench loop from independently graded source episodes."""

from collections import deque
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .workbench_source import WorkBenchSourcePrefix, _ENDPOINT, _GENERIC_SHELL_RUNTIME, _read, _replay_native_state, _require


class _RejectedCalendarTool:
    """Keep the original tool contract and request a corrected response once."""

    def __init__(self, request, turns):
        self.request = request
        self.remaining = turns
        self.dispatched = False

    def bind(self, invoke, output):
        def retry(protocol, body, request_id=None):
            if self.dispatched:
                return invoke(protocol, body, request_id=request_id)
            _require(protocol == "chat" and request_id == f"{output.name}-0001"
                     and {"stream": False, "thinking": {"type": "disabled"}, **body} == self.request,
                     "The WorkBench request differs from its sealed rejection")
            hint = {"role": "user", "content":
                    "Use the declared workbench_call function for calendar searches. "
                    "Set tool_name to the listed calendar tool and pass its parameters under arguments."}
            self.dispatched = True
            write_json(output / "continued-workbench-calendar.json",
                       {"discarded_call": "source-000006-0001", "first_new_call": request_id})
            return invoke(protocol, {**body, "messages": [*body["messages"], hint]}, request_id=request_id)

        return retry


class WorkBenchMiniAgentToolPrefix(WorkBenchSourcePrefix):
    """Rebuild GEPA's prior measurements without replaying paid model requests."""

    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        status = _read(run / "status.json")
        _require(
            set(binding) == {"directory", "manifest_sha256", "workbench_miniagent_tool_prefix"}
            and digest(manifest) == binding["manifest_sha256"]
            and old["image"] == image and old["upstream_commit"] == upstream
            and (old["algorithm"]["name"], old["harness"], old["source"]["name"]) == ("gepa", "miniagent", "workbench")
            and old["scope"] == "development_only" and not old["formal_data_used"] and not old["runs_formal_eval"]
            and old["model"] == "deepseek-flash" and old["worker"]["type"] == "llm"
            and not any(old.get(k) for k in ("resume_from", "invocation_prefix", "first_source_call", "frozen"))
            and not (run / "trust/selection.json").exists()
            and status["status"] == "failed" and status["error"] == "Native WorkBench agent did not finish"
            and all(old.get(k) == v for k, v in recipe.items() if k != "invocation_prefix"),
            "Expected GEPA's original WorkBench developer run",
        )
        boundary = "source-000006-0001"
        rejection = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", boundary)
        _require(rejection is not None, "Missing the original WorkBench provider rejection")
        error, request, choice = rejection
        options = [t["function"]["name"] for t in request["tools"]]
        attempted = [t["function"]["name"] for t in choice["message"]["tool_calls"]]
        _require(error == "ValueError: Provider returned a tool outside the declared call contract"
                 and options == ["workbench_call"] and attempted == ["workbench_call", "calendar.search_events"],
                 "Expected one undeclared calendar function in the original WorkBench response")
        path = run / "invocations/source-000006"
        self.interrupted = _read(path / "input.json")
        stopped = _read(path / "result.json")
        proc = _read(path / "process.json")
        native = stopped["document"]["native_result"]
        _require(stopped["input_sha256"] == signature(self.interrupted) and not proc["returncode"]
                 and proc["inference_calls"] == 1 and native["stop_reason"].startswith("llm_error:")
                 and native["messages"] == request["messages"],
                 "The WorkBench failure does not bind to the rejected first request")
        self.tail = _RejectedCalendarTool(request, self.interrupted["config"]["max_turns"])
        self.tails = {"source-000001": self.tail}
        self.miniagent_prefix = self

        episodes = deque()
        self.workers = {}
        for name, question, answer, *_ in settled(run, "chat", _ENDPOINT, witnessed_rejection=boundary):
            if name.startswith("source-"):
                episodes.append((name, answer))
            else:
                _require(name == f"text-worker-{len(self.workers)+1:08d}", "Unexpected WorkBench worker order")
                self.workers[name] = question, answer
        self.worker_ids = frozenset(self.workers)
        _require(len(self.workers) == 2, "Missing original GEPA prompts")
        self.archive, self.witnesses = self._restore_episodes(old, episodes)
        ledger = ledger_status(run / "provider-chat")
        self.usage = {"requests": len(ledger["calls"]), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(run, self.usage["requests"])

    def _restore_episodes(self, plan, provider_rows):
        run = self.source
        benchmark = create_benchmark(plan["source"])
        splits = benchmark.load()
        tasks = {t.task_id: t for role in ("train", "dev") for t in splits[role]}
        traces = [(path, row) for path in sorted((run / "trust/native/trajectories").glob("*.json"))
                  for row in _read(path).get("trajectories", ())]
        _require(len(traces) == 5, "Expected five completed WorkBench source rollouts")
        replay, witnesses = deque(), []
        for index, (path, trace) in enumerate(traces, 1):
            ident = f"source-{index:06d}"
            directory = run / "invocations" / ident
            files = [directory / name for name in ("input.json", "process.json", "result.json")]
            inputs, proc, result = map(_read, files)
            call_count = proc["inference_calls"]
            _require(type(call_count) is int and call_count > 0 and not proc["returncode"],
                     "WorkBench source process did not complete")
            calls = [provider_rows.popleft() for _ in range(call_count)]
            _require([r[0] for r in calls] == [f"{ident}-{i:04d}" for i in range(1, call_count + 1)],
                     "WorkBench provider request order changed")
            native = result["document"]["native_result"]
            state_path = run / "environment-workbench" / f"{index:06d}.json"
            state = _read(state_path)
            event = state["event"]
            task = tasks[event["task_id"]]
            snap = inputs["snapshot_id"]
            snapshot = run / "trust/native/snapshots" / f"{snap}.json"
            native_adapter.snapshots.load_verified(snapshot, snapshot_id=snap)
            recorded, *messages = trace["messages"]
            _require(
                result["input_sha256"] == signature(inputs) and native["stop_reason"] == "completed"
                and calls[-1][1]["choices"][0]["message"]["content"] == native["answer"] == trace["output"]
                and state["runtime"] == inputs["environment"] and state["snapshot_id"] == event["snapshot_id"] == snap
                and task.question == inputs["prompt"] and trace["task"] == native_adapter.records.task_record(task)
                and event["task_checksum"] == task.metadata["task_checksum"]
                and event["data_checksum"] == task.metadata["data_checksum"]
                and recorded["type"] == "RunConfig" and recorded["snapshot_id"] == snap
                and messages == [*native["messages"], *state["tools"], event]
                and trace["usage"] == {"model_calls": native["usage"], "turns": native["turns"]},
                "Archived WorkBench output is not bound to the task, snapshot and native state",
            )
            grade, _ = _replay_native_state(plan, task, state, _GENERIC_SHELL_RUNTIME)
            _require(grade == {k: event[k] for k in ("metrics", "actions")} and grade["metrics"] == trace["metrics"],
                     "WorkBench native score no longer reproduces")
            values = {k: v for k, v in trace.items() if k != "task"}
            replay.append((snap, task, native_adapter.records.decode({**values, "messages": messages}, task=task)))
            witnesses.append({str(p.relative_to(run)): digest(p) for p in (*files, path, state_path, snapshot)})
        _require(not provider_rows, "Unmatched original WorkBench source requests")
        return replay, witnesses

    def take(self, output, payload):
        if output.name in self.tails:
            expected = self.interrupted
            _require(Path(payload["config"]["source_dir"]).resolve() == output.parents[1] / "seed"
                     and Path(expected["config"]["source_dir"]).resolve() == self.source / "seed",
                     "Unexpected WorkBench seed location")
            config = {**payload["config"], "source_dir": expected["config"]["source_dir"]}
            runtime = dict(payload["environment"])
            archived = expected["environment"]
            if (archived["implementation_sha256"], runtime["implementation_sha256"]) == _GENERIC_SHELL_RUNTIME:
                runtime["implementation_sha256"] = archived["implementation_sha256"]
                _require(runtime.pop("tool_catalog") == "generic" and runtime.pop("claude_transport") == "shell",
                         "Unexpected WorkBench tool contract")
            _require(not self.archive and not self.workers and {**payload, "config": config, "environment": runtime} == expected,
                     "The resumed WorkBench tool invocation differs from its sealed input")

    def bind(self, runtime):
        async def run(agent, task):
            if not self.archive:
                return await runtime(agent, task)
            snapshot, expected, result = self.archive.popleft()
            _require(expected == task and agent.snapshot.id == snapshot,
                     "The native WorkBench source order changed")
            return result

        return run

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.workers, self.worker_ids)

    def verify_history(self, trust):
        original = _read(self.source / "trust/events.json")
        _require(self.tail.dispatched and not self.workers and not self.archive
                 and _read(trust / "events.json")[:len(original)] == original,
                 "WorkBench native history did not preserve the verified prefix")
        write_json(trust / "continued-workbench-gepa.json",
                   {"source": str(self.source), "reused_episodes": self.witnesses, "model_calls_in_replay": 0})
