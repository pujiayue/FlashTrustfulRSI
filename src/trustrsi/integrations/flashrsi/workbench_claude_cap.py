"""Continue a WorkBench GEPA study from a completed budget-limited answer."""

from collections import defaultdict, deque
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from trustrsi.deepseek_anthropic import MESSAGES_URL, validate_message
from trustrsi.evidence.invocation_prefix import settled_spend
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .runtime.validation import infrastructure_issues
from .workbench_source import _CALL_HINT_RUNTIME, _ENDPOINT, _invocation, _read, _replay_native_state, _require


_LIMIT = "WorkBench tool call limit exceeded"


def _budget_limited_event(episode, task, rows, tool_limit):
    (call,) = rows[-2][2]["content"]
    _require(
        episode["status"] == "failed" and episode["tool_error"] == _LIMIT
        and len(episode["tools"]) == tool_limit
        and call["type"] == "tool_use" and call["name"].startswith("mcp__trustrsi_task__wb_"),
        "Expected one rejected WorkBench request just before the completed answer",
    )
    (result,) = (
        block for item in rows[-1][1]["messages"] if isinstance(item["content"], list)
        for block in item["content"]
        if block.get("type") == "tool_result" and block["tool_use_id"] == call["id"]
    )
    _require(result["content"] == [{"type": "text", "text": '{"error": "WorkBench tool call limit exceeded"}'}],
             "Expected the original tool-limit result for the rejected request")
    return {
        "type": "WorkBenchVerifier", "task_id": task.task_id, "task_checksum": task.metadata["task_checksum"],
        "data_checksum": task.metadata["data_checksum"], "snapshot_id": episode["snapshot_id"],
        "revision": episode["runtime"]["revision"], "ground_truth_version": "v2",
    }


class WorkBenchClaudeCapPrefix:
    """Reuse independently regraded task state and sealed GEPA worker replies."""

    replay_worker_invocations = False

    def __init__(self, binding, recipe, image, upstream):
        self.source = source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        old = _read(manifest)
        status = _read(source / "status.json")
        _require(
            set(binding) == {"directory", "manifest_sha256", "workbench_claude_cap_prefix"}
            and digest(manifest) == binding["manifest_sha256"] and old["image"] == image
            and old["upstream_commit"] == upstream
            and (old["algorithm"]["name"], old["harness"], old["source"]["name"]) == ("gepa", "claude_code", "workbench")
            and old["worker"]["type"] == "llm" and old["model"] == "deepseek-flash"
            and old["scope"] == "development_only" and not old["formal_data_used"] and not old["runs_formal_eval"]
            and not any(old.get(k) for k in ("invocation_prefix", "resume_from", "first_source_call"))
            and status["status"] == "failed" and status["error"] == "WorkBench tool execution failed: " + _LIMIT
            and not (source / "trust/selection.json").exists()
            and all(old.get(k) == v for k, v in recipe.items() if k != "invocation_prefix"),
            "Expected the sealed Claude Code GEPA WorkBench limit failure with an unchanged recipe",
        )
        environment, = old["environments"]
        _require(environment["claude_transport"] == "mcp" and environment["max_tool_calls"] == 48,
                 "Expected the original bounded WorkBench tool environment")
        workers = tuple(settled(source, "chat", _ENDPOINT))
        _require([row[0] for row in workers] == ["text-worker-00000001", "text-worker-00000002"],
                 "Missing the two original GEPA worker replies")
        self.workers = {name: (request, reply) for name, request, reply, *_ in workers}
        self.worker_ids = frozenset(self.workers)
        messages = tuple(settled(source, "messages", MESSAGES_URL))
        groups = defaultdict(list)
        for row in messages:
            validate_message(row[2])
            groups[row[0].rsplit("-", 1)[0]].append(row)
        _require([len(rows) for rows in groups.values()] == [4, 5, 4, 7, 6, 29],
                 "Unexpected historical WorkBench source invocation lengths")
        all_calls = (*workers, *messages)
        self.usage = dict(requests=len(all_calls), input_tokens=sum(r[3] for r in all_calls),
                          output_tokens=sum(r[4] for r in all_calls))
        self.spent = settled_spend(source, len(all_calls))
        self.ready, self.proof = deque(), []
        self._restore(old, groups, environment["max_tool_calls"])

    def _restore(self, recipe, groups, tool_limit):
        source = self.source
        benchmark = create_benchmark(recipe["source"])
        splits = benchmark.load()
        tasks = {t.task_id: t for split in ("train", "dev") for t in splits[split]}
        traces = deque((path, row) for path in sorted((source / "trust/native/trajectories").glob("*.json"))
                       for row in _read(path).get("trajectories", ()))
        _require(len(traces) == len(groups) - 1, "Expected all five native WorkBench grades before the last limit")
        for ordinal, (invocation, rows) in enumerate(groups.items(), 1):
            _require(invocation == f"source-{ordinal:06d}"
                     and [r[0] for r in rows] == [f"{invocation}-{i:04d}" for i in range(1, len(rows) + 1)],
                     "WorkBench source request ordering changed")
            folder = source / "invocations" / invocation
            paths, inputs, process, document = _invocation(folder, calls=len(rows), status="finished")
            reply = rows[-1][2]
            final_text = "\n".join(block["text"] for block in reply["content"] if block["type"] == "text")
            _require(not process.get("wire_errors") and not infrastructure_issues(document)
                     and reply["stop_reason"] == "end_turn" and final_text == document["output"],
                     "WorkBench native trajectory does not match its final official reply")
            receipt = source / "environment-workbench" / f"{ordinal:06d}.json"
            episode = _read(receipt)
            task = tasks[episode.get("event", episode)["task_id"]]
            snapshot = inputs["snapshot_id"]
            path = source / "trust/native/snapshots" / f"{snapshot}.json"
            expected_files = {key: sha256(file.content).hexdigest() for key, file in
                              native_adapter.snapshots.load_verified(path, snapshot_id=snapshot).files.items()}
            _require(episode["snapshot_id"] == snapshot and episode["runtime"] == inputs["environment"]
                     and inputs.get("original_prompt", inputs["prompt"]) == task.question
                     and document["usage"]["ftrsi_materialized_files"] == expected_files,
                     "WorkBench task, snapshot or materialized files changed")
            grade, _ = _replay_native_state(recipe, task, episode, _CALL_HINT_RUNTIME)
            events = [*document["messages"], *episode["tools"]]
            before_limit = ordinal < len(groups)
            witnesses = [*paths, receipt, path]
            if before_limit:
                trace, row = traces.popleft()
                witnesses.append(trace)
                event = episode["event"]
                _require(event["task_checksum"] == task.metadata["task_checksum"]
                         and event["data_checksum"] == task.metadata["data_checksum"]
                         and grade == {k: event[k] for k in grade}
                         and row["messages"][1:] == [*events, event]
                         and row["task"] == native_adapter.records.task_record(task)
                         and row["output"] == document["output"] and row["usage"] == document["usage"]
                         and row["metrics"] == grade["metrics"],
                         "WorkBench native archived grade or task chain changed")
            else:
                event = {**_budget_limited_event(episode, task, rows, tool_limit), **grade}
                events.append({"type": "WorkBenchToolLimit", "allowed_calls": tool_limit, "rejected_calls": 1,
                               "grading": "independent_state_before_rejected_calls"})
            record = {k: v for k, v in document.items() if k != "task"}
            trajectory = native_adapter.records.decode({**record, "messages": [*events, event]}, task=task)
            (graded,) = benchmark.grade((trajectory,))
            _require(graded.metrics == grade["metrics"], "WorkBench independent grade did not reproduce")
            self.ready.append((snapshot, task, graded))
            self.proof.append({"task_id": task.task_id, "snapshot_id": snapshot, "score": graded.metrics,
                               "original_tool_limit": not before_limit,
                               "witnesses": {str(p.relative_to(source)): digest(p) for p in witnesses}})

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.workers, self.worker_ids)

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                return await runtime(agent, task)
            snapshot, expected, trajectory = self.ready.popleft()
            _require(agent.snapshot.id == snapshot and task == expected,
                     "WorkBench replay changed the original task or snapshot")
            return trajectory

        return run

    def verify_history(self, trust):
        archived = _read(self.source / "trust/events.json")
        current = _read(trust / "events.json")
        _require(not self.workers and not self.ready and current[:len(archived)] == archived,
                 "WorkBench did not reproduce the sealed native history")
        write_json(trust / "continued-workbench-claude-cap.json", {
            "source": str(self.source), "reused_episodes": self.proof, "model_calls_in_replay": 0,
        })
