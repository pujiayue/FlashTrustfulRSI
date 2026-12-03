"""Resume an ordinary BFCL conversation before its first excess function call."""

from collections import deque
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .bfcl_receipts import (
    _CHAT, _read, _require, _verify_rejected_tools, closed_trajectory, replay_simulator,
)
from .bfcl_source_budget import _checkout, _normalized, _tool_arguments


_FINISH_AT_LIMIT = (
    "Respect remaining_function_calls for the current user turn. Use only the values supported "
    "by the user request and prior observations. Issue one function call at a time. When the "
    "allowance reaches zero, call bfcl_finish_turn without issuing further function calls."
)


def _checked_target(source, calls, ordinal, snapshot):
    invocation = f"source-{ordinal:06d}"
    path = source / "invocations" / invocation
    files = [path / name for name in ("input.json", "process.json", "result.json")]
    inputs, process, result = map(_read, files)
    document = result["document"]
    rows = [row for row in calls if row[0].startswith(invocation + "-")]
    _require(
        process["returncode"] == 0 and process["inference_calls"] == len(rows) > 0
        and [row[0] for row in rows] == [f"{invocation}-{i:04d}" for i in range(1, len(rows) + 1)]
        and inputs["snapshot_id"] == snapshot and result["input_sha256"] == signature(inputs)
        and document["status"] == "finished",
        "BFCL target was not completed against its original snapshot and official requests",
    )
    _verify_rejected_tools(process["wire_errors"], rows, redacted_shell="bash")
    return inputs, document, rows, files


class _BFCLAllowanceBoundary:
    invocation = "source-000001"

    def __init__(self, inputs, replies, boundary, receipt, task_id, files):
        self.inputs = inputs
        self.replies = replies
        self.boundary = boundary
        self.task_id = task_id
        self.proof = {
            "failed_episode_sha256": digest(receipt), "retained_calls": [row[0] for row in replies],
            "original_first_excess_reply": boundary[0], "witnesses": {p.name: digest(p) for p in files},
        }
        self.used = False

    def bind(self, out, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        _require({**payload, "config": config} == self.inputs, "BFCL resumed target or environment differs")
        index = 0

        def transport(protocol, body, request_id=None):
            nonlocal index
            _require(protocol == "chat" and request_id == f"{self.invocation}-{index+1:04d}",
                     "Unexpected BFCL source transport")
            if index <= len(self.replies):
                original = self.replies[index] if index < len(self.replies) else self.boundary
                _, expected, response, *_ = original
                actual = {"thinking": {"type": "disabled"}, "stream": False, **body}
                _require(_normalized(actual) == _normalized(expected), "BFCL archived tool observations changed")
                index += 1
                if index <= len(self.replies):
                    reply = deepcopy(response)
                    for call in reply["choices"][0]["message"]["tool_calls"]:
                        call["function"]["arguments"] = _tool_arguments(call, _checkout(expected), _checkout(actual))
                    return reply
                self.used = True
                write_json(out / "continued-bfcl-allowance.json", {**self.proof, "first_new_call": request_id})
            else:
                index += 1
            first, *rest = body["messages"]
            _require(first["role"] == "system", "Expected a BFCL target system message")
            guided = {**first, "content": first["content"] + "\n\n" + _FINISH_AT_LIMIT}
            return invoke(protocol, {**body, "messages": [guided, *rest]}, request_id=request_id)

        return transport


class BFCLRrsiSourceLimitPrefix:
    """Reuse the completed source grades and explicitly honor the existing allowance."""

    def __init__(self, binding, recipe, image, upstream):
        self.source = source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        old = _read(manifest)
        status = _read(source / "status.json")
        _require(
            set(binding) == {"directory", "manifest_sha256", "bfcl_rrsi_source_limit"}
            and digest(manifest) == binding["manifest_sha256"]
            and (old["algorithm"]["name"], old["harness"], old["source"]["name"]) == ("rrsi", "opencode", "bfcl")
            and old["image"] == image and old["upstream_commit"] == upstream
            and old["model"] == "deepseek-flash" and old["scope"] == "development_only"
            and not old["formal_data_used"] and not old["runs_formal_eval"] and not old.get("invocation_prefix")
            and status["status"] == "failed" and "tool_rpc_limit" in status["error"]
            and not (source / "trust/selection.json").exists(),
            "Expected a sealed ordinary RRSI OpenCode BFCL tool-limit exit",
        )
        _require(all(old.get(key) == value for key, value in recipe.items() if key != "invocation_prefix"),
                 "BFCL continuation changed the recipe")
        environment, = old["environments"]
        _require(environment["report_remaining_calls"] is True and environment["max_calls_per_turn"] == 24,
                 "Expected original BFCL function allowance and visible remaining count")
        calls = tuple(settled(source, "chat", _CHAT))
        _require(len(calls) == 69 and all(row[0].startswith("source-") for row in calls),
                 "Expected original official source replies before any worker")
        self.usage = dict(requests=len(calls), input_tokens=sum(r[3] for r in calls),
                          output_tokens=sum(r[4] for r in calls))
        self.spent = settled_spend(source, len(calls))
        self.snapshot = native_adapter.snapshots.load_verified(source / "trust/initial.json").id
        benchmark = create_benchmark(old["source"])
        splits = benchmark.load()
        tasks = {task.task_id: task for split in ("train", "dev") for task in splits[split]}
        env = source / "environment-bfcl"
        episodes = sorted(env.glob("*.json"))
        _require([p.name for p in episodes] == [f"{i:06d}.json" for i in range(1, 5)],
                 "Expected three finished BFCL episodes and the interrupted fourth")
        self.ready = deque()
        self.episodes = []
        for ordinal, receipt in enumerate(episodes[:-1], 1):
            event = (archive := _read(receipt))["event"]
            task = tasks[event["task_id"]]
            _require(archive["status"] == "completed" and not archive["handoffs"]
                     and event["snapshot_id"] == self.snapshot
                     and event["task_checksum"] == task.metadata["task_checksum"],
                     "BFCL completed episode differs from the frozen task or snapshot")
            inputs, document, replies, files = _checked_target(source, calls, ordinal, self.snapshot)
            replay_simulator(benchmark, task, environment, archive, inputs)
            trajectory = closed_trajectory(task, inputs, document, archive)
            (graded,) = benchmark.grade((trajectory,))
            self.ready.append((task, graded))
            self.episodes.append({
                "task": task.task_id, "metrics": graded.metrics, "calls": len(replies),
                "witnesses": {str(p.relative_to(source)): digest(p) for p in (*files, receipt)},
            })
        terminal = _read(episodes[-1])
        inputs, _, replies, files = _checked_target(source, calls, 4, self.snapshot)
        first_excess = next(i for i, row in enumerate(terminal["tools"])
                            if row["response"].get("interrupted") == "tool_rpc_limit")
        _require(terminal["status"] == "failed" and not terminal["handoffs"]
                 and terminal["native"]["evidence"]["complete"] is False and first_excess == 31
                 and len(replies) == 19 and replies[12][0] == "source-000004-0013"
                 and terminal["tools"][first_excess-1]["response"]["remaining_function_calls"] == 0,
                 "Unexpected BFCL first excess function invocation")
        self.partial_target = _BFCLAllowanceBoundary(
            inputs, replies[:12], replies[12], episodes[-1], terminal["task_id"], files,
        )

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                _require(self.partial_target.used or task.task_id == self.partial_target.task_id,
                         "BFCL resumed task differs from the interrupted episode")
                return await runtime(agent, task)
            expected, trajectory = self.ready.popleft()
            _require(expected == task and agent.snapshot.id == self.snapshot, "BFCL replay task or snapshot differs")
            return trajectory

        return run

    def verify_history(self, directory):
        _require(not self.ready and self.partial_target.used, "BFCL source replay did not reach the missing episode")
        write_json(directory / "continued-bfcl-rrsi-source.json", {
            "source": str(self.source), "completed_episodes": self.episodes,
            "boundary": self.partial_target.proof, "new_model_calls_in_replay": 0,
        })
