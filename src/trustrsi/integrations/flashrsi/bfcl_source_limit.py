"""Resume an ordinary BFCL conversation before its first excess function call."""

from collections import deque
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .bfcl_receipts import (
    _CHAT, _read, _require, _verify_codex_tool_rejections, _verify_rejected_tools,
    closed_trajectory, replay_simulator, same_bfcl_runtime,
)
from .bfcl_source_budget import _checkout, _normalized, _tool_arguments
from .runtime.codex_archive import CodexResponseArchive
from .runtime.responses import DeepSeekResponsesProvider, validate_response


_FINISH_AT_LIMIT = (
    "Respect remaining_function_calls for the current user turn. Use only the values supported "
    "by the user request and prior observations. Issue one function call at a time. When the "
    "allowance reaches zero, call bfcl_finish_turn without issuing further function calls."
)


def _checked_target(source, calls, ordinal, snapshot, *, codex=False):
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
    if codex:
        _verify_codex_tool_rejections(process["wire_errors"], rows)
    else:
        _verify_rejected_tools(process["wire_errors"], rows, redacted_shell="bash")
    return inputs, document, rows, files


def _closed_episode(source, calls, ordinal, receipt, benchmark, task, environment, snapshot, *, codex=False):
    archive = _read(receipt)
    event = archive["event"]
    _require(archive["status"] == "completed" and not archive["handoffs"]
             and event["snapshot_id"] == snapshot and event["task_checksum"] == task.metadata["task_checksum"],
             "BFCL completed episode differs from the frozen task or snapshot")
    inputs, document, replies, files = _checked_target(source, calls, ordinal, snapshot, codex=codex)
    replay_simulator(benchmark, task, environment, archive, inputs, archived_without_hints=codex)
    trajectory = closed_trajectory(task, inputs, document, archive)
    (graded,) = benchmark.grade((trajectory,))
    return graded, {
        "task": task.task_id, "metrics": graded.metrics, "calls": len(replies),
        "witnesses": {str(p.relative_to(source)): digest(p) for p in (*files, receipt)},
    }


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


class _BFCLSourceLimitPrefix:
    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                tail = self.partial_target
                _require(tail.used or (task.task_id == tail.task_id and agent.snapshot.id == tail.inputs["snapshot_id"]),
                         "BFCL resumed task or snapshot differs from the interrupted episode")
                return await runtime(agent, task)
            snapshot, expected, trajectory = self.ready.popleft()
            _require(expected == task and agent.snapshot.id == snapshot, "BFCL replay task or snapshot differs")
            return trajectory

        return run

    def verify_history(self, directory):
        _require(not self.ready and self.partial_target.used, "BFCL source replay did not reach the missing episode")
        write_json(directory / "continued-bfcl-rrsi-source.json", {
            "source": str(self.source), "completed_episodes": self.episodes,
            "boundary": self.partial_target.proof, "new_model_calls_in_replay": 0,
        })


class BFCLRrsiSourceLimitPrefix(_BFCLSourceLimitPrefix):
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
        snapshot = native_adapter.snapshots.load_verified(source / "trust/initial.json").id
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
            task = tasks[_read(receipt)["event"]["task_id"]]
            graded, proof = _closed_episode(source, calls, ordinal, receipt, benchmark, task, environment, snapshot)
            self.ready.append((snapshot, task, graded))
            self.episodes.append(proof)
        terminal = _read(episodes[-1])
        inputs, _, replies, files = _checked_target(source, calls, 4, snapshot)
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

class _BFCLCodexAllowanceBoundary:
    invocation = "source-000001"

    def __init__(self, source, archive, inputs, task_id, receipt, files):
        self.source, self.archive, self.inputs, self.task_id = source, archive, inputs, task_id
        self.prepare_bundle = archive.pin_clock
        self.proof = {
            "failed_episode_sha256": digest(receipt), "retained_calls": 17,
            "original_first_excess_reply": f"{archive.invocation}-0018",
            "witnesses": {p.name: digest(p) for p in files},
        }

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    @staticmethod
    def _correct(body):
        return {**body, "instructions": body["instructions"] + "\n\n"
                "The function allowance for the current user turn is exhausted. Use bfcl_finish_turn now "
                "without making another bfcl_call. Do not invent successful actions."}

    def bind(self, out, payload, send):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        archived = self.inputs["environment"]
        _require(
            same_bfcl_runtime(archived, payload["environment"], allow_without_hints=True)
            and {**payload, "config": config, "environment": archived} == self.inputs,
            "BFCL resumed Codex payload changed",
        )
        return self.archive.bind_transport(
            out, send, source=self.source, resume_request=self._correct, runtime_invocation=self.invocation,
        )


class BFCLCodexSourceLimitPrefix(_BFCLSourceLimitPrefix):
    """Reuse prior BFCL source episodes before the original excess tool request."""

    def __init__(self, binding, recipe, image, upstream):
        self.source = source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        old = _read(manifest)
        status = _read(source / "status.json")
        algorithm = old["algorithm"]["name"]
        _require(
            set(binding) == {"directory", "manifest_sha256", "bfcl_codex_source_limit"}
            and digest(manifest) == binding["manifest_sha256"] and old["image"] == image
            and old["upstream_commit"] == upstream and old["harness"] == "codex" and old["source"]["name"] == "bfcl"
            and algorithm in ("gepa", "rrsi") and old["target"]["container_sandbox"] is True
            and old["model"] == "deepseek-flash" and old["scope"] == "development_only"
            and not old["formal_data_used"] and not old["runs_formal_eval"] and not old.get("invocation_prefix")
            and not (source / "trust/selection.json").exists()
            and status["status"] == "failed" and "no complete native replay verdict" in status["error"]
            and all(old.get(key) == value for key, value in recipe.items() if key != "invocation_prefix"),
            "Expected the sealed GEPA or RRSI Codex BFCL tool-limit exit",
        )
        count, response_count, first_excess = (8, 143, 36) if algorithm == "gepa" else (4, 75, 33)
        environment, = old["environments"]
        _require(environment["max_calls_per_turn"] == 24 and not environment.get("report_remaining_calls"),
                 "Expected the original BFCL simulator allowance without added hints")
        messages = tuple(settled(source, "responses", DeepSeekResponsesProvider.endpoint))
        workers = tuple(settled(source, "chat", _CHAT))
        expected_workers = [f"text-worker-{i:08d}" for i in range(1, 4)] if algorithm == "gepa" else []
        _require(len(messages) == response_count and [r[0] for r in workers] == expected_workers,
                 "Missing settled Codex source or text worker replies")
        for _, _, reply, *_ in messages:
            validate_response(reply)
        self.workers = {ident: (request, reply) for ident, request, reply, *_ in workers}
        self.worker_ids = frozenset(self.workers)
        calls = (*messages, *workers)
        self.usage = dict(requests=len(calls), input_tokens=sum(r[3] for r in calls),
                          output_tokens=sum(r[4] for r in calls))
        self.spent = settled_spend(source, len(calls))
        benchmark = create_benchmark(old["source"])
        splits = benchmark.load()
        tasks = {task.task_id: task for split in ("train", "dev") for task in splits[split]}
        episodes = sorted((source / "environment-bfcl").glob("*.json"))
        _require([p.name for p in episodes] == [f"{i:06d}.json" for i in range(1, count + 1)],
                 "Unexpected BFCL simulator receipt ordering")
        self.ready, self.episodes = deque(), []
        for ordinal, receipt in enumerate(episodes[:-1], 1):
            event = _read(receipt)["event"]
            task = tasks[event["task_id"]]
            snapshot = event["snapshot_id"]
            native_adapter.snapshots.load_verified(source / "trust/native/snapshots" / f"{snapshot}.json",
                                                   snapshot_id=snapshot)
            graded, proof = _closed_episode(
                source, messages, ordinal, receipt, benchmark, task, environment, snapshot, codex=True,
            )
            self.ready.append((snapshot, task, graded))
            self.episodes.append(proof)
        self.partial_target = self._boundary(old, messages, episodes[-1], count, first_excess)

    def _boundary(self, old, messages, receipt, ordinal, first_excess):
        episode = _read(receipt)
        invocation = f"source-{ordinal:06d}"
        seed = _read(self.source / "invocations" / invocation / "input.json")["snapshot_id"]
        inputs, _, replies, files = _checked_target(self.source, messages, ordinal, seed, codex=True)
        idx = next(i for i, item in enumerate(episode["tools"], 1)
                   if item["response"].get("interrupted") == "tool_rpc_limit")
        (attempt,) = replies[17][2]["output"]
        _require(
            episode["status"] == "failed" and not episode["handoffs"] and idx == first_excess
            and episode["native"]["evidence"]["complete"] is False
            and attempt["type"] == "function_call" and attempt["name"] == "exec_command"
            and any(item.get("type") == "function_call_output" and item["call_id"] == attempt["call_id"]
                    and "tool_rpc_limit" in item["output"] for item in replies[18][1]["input"]),
            "The BFCL Codex continuation does not match the witnessed first excess tool call",
        )
        archive = CodexResponseArchive(self.source, invocation, old["budget"]["per_call_output"])
        expected, _, checksum = archive.entries[17]
        archive.entries = [*archive.entries[:17], (expected, None, checksum)]
        return _BFCLCodexAllowanceBoundary(self.source, archive, inputs, episode["task_id"], receipt, files)

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.workers, self.worker_ids)

    def verify_history(self, directory):
        archived = _read(self.source / "trust/events.json")
        current = _read(directory / "events.json")
        _require(not self.workers and current[:len(archived)] == archived,
                 "BFCL Codex did not restore the native source history")
        super().verify_history(directory)
