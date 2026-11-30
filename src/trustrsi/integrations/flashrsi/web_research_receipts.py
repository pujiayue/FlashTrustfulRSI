"""Verify public research source scores with sealed independent judge replies."""

import json
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import text_worker_transport
from trustrsi.integrations.flashrsi import native_adapter

from .runtime.role_relay import role_relay
from .web_research import WebResearchEnvironment


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _same_judge_usage(archived, replayed):
    # SDK versions emit these optional prompt counters as null or omit them.
    def normalize(usage):
        if not isinstance(usage, dict):
            return usage
        details = usage.get("prompt_tokens_details")
        if not isinstance(details, dict):
            return usage
        ignored = {"image_tokens", "text_tokens"}
        return {**usage, "prompt_tokens_details": {
            key: value for key, value in details.items() if key not in ignored or value is not None
        }}

    return normalize(archived) == normalize(replayed)


def replay_judge(receipts, output_limit):
    replies = {name: (request, response) for name, request, response, *_ in receipts}

    def offline(*args, **kwargs):
        raise ValueError("Only sealed judge replies may score archived source tasks")

    provider = SimpleNamespace(budget=SimpleNamespace(per_call_output=output_limit), invoke=offline)
    return text_worker_transport(provider, replies, frozenset(replies)), replies


def bind_web_episode_replay(ready, runtime):
    """Reuse exact audited episodes before allowing the next native task."""
    async def run(agent, task):
        if not ready:
            return await runtime(agent, task)
        snapshot, expected, trajectory = ready.popleft()
        _require(agent.snapshot.id == snapshot and task == expected,
                 "Native research source order or snapshot changed")
        return trajectory

    return run


async def verify_web_episode(run, benchmark, tasks, judge, index, invocation, archive, calls, *, miniagent):
    trace, row = archive
    files = tuple(invocation / name for name in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, files)
    document = result["document"]
    if miniagent:
        native = document["native_result"]
        _require(native["stop_reason"] == "completed", "Archived web target did not finish")
        document = {"status": "finished", "output": native["answer"], "messages": native["messages"]}
    task = tasks[row["task"]["task_id"]]
    snapshot = inputs["snapshot_id"]
    retrieval, event = row["messages"][-2:]
    _require(
        signature(inputs) == result["input_sha256"] and not process["returncode"]
        and not process.get("wire_errors") and process["inference_calls"] == calls > 0
        and inputs.get("original_prompt", inputs["prompt"]) == task.question
        and snapshot == row["messages"][0]["snapshot_id"]
        and document["status"] == row["status"] == "finished" and document["output"] == row["output"]
        and document["messages"] == row["messages"][1:-2]
        and retrieval["type"] == "PublicWebRetrieval"
        and any(operation["result"].get("matches") for operation in retrieval["operations"]),
        "Archived web research episode differs from its native target or retrieval result",
    )
    wide = benchmark.name == "widesearch"
    grader = WebResearchEnvironment.graders[benchmark.name]
    with role_relay({"judge": judge}, f"{benchmark.name}-{index}") as (roles, used, errors):
        llm = {key: roles["judge"][key] for key in ("model_name", "api_key", "base_url")}
        checked, usage = await grader(
            benchmark, task, document["output"], {"llm": llm, "timeout": 120, "max_retries": 0},
        )
    count = used["judge"]
    _require(
        (wide or count == 1) and not errors
        and _same_judge_usage(row["usage"]["benchmark_judge"], usage)
        and event == {**checked, "judge_calls": count, "judge_model": "deepseek-flash",
                      "task_id": task.task_id, "task_checksum": task.metadata["task_checksum"],
                      "snapshot_id": snapshot},
        "The independent web research verdict changed during offline replay",
    )
    trajectory = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
    graded, = benchmark.grade((trajectory,))
    _require(graded.metrics == row["metrics"], "Web research score did not reproduce")
    proof = {"task_id": task.task_id, "scores": row["metrics"],
             "witnesses": {str(path.relative_to(run)): digest(path) for path in (*files, trace)}}
    return (snapshot, task, graded), proof
