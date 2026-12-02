"""Three native web-research scorers sharing a task-local search and host judge."""

import asyncio
from contextvars import ContextVar
from dataclasses import replace
from itertools import count
from pathlib import Path

from trustrsi.core.plugins import PluginSpec
from trustrsi.provider import write_json
from .runtime.public_search import PublicSearchTools
from .runtime.role_relay import role_relay
from .runtime.tools import run_with_tools


archived_public_tools = ContextVar("archived_public_tools", default=None)


async def browse_grade(bench, task, output, config):
    from flashrsi.benchmarks.browsecomp._official import decrypt, REVISION
    from flashrsi.integrations._browsecomp_judge import judge

    row = bench._rows_by_id[task.task_id]
    correct, usage = await judge(
        decrypt(row["problem"], row["canary"]), decrypt(row["answer"], row["canary"]), output, config
    )
    return {"type": "BrowseCompVerifier", "judge_revision": REVISION, "correct": correct}, usage


async def deep_grade(bench, task, output, config):
    from flashrsi.benchmarks.deepsearchqa._official import REVISION
    from flashrsi.integrations._deepsearchqa_judge import judge

    counts, usage = await judge(bench._rows_by_id[task.task_id], output, {**config, "provider": "openai"})
    return {
        "type": "DeepSearchQAVerifier",
        "judge_revision": REVISION,
        "judge_provider": "openai",
        "judge_profile": "custom",
        "counts": counts,
    }, usage


async def wide_grade(bench, task, output, config):
    from flashrsi.benchmarks.widesearch import REVISION, _scores
    from flashrsi.integrations._widesearch_grade import evaluate

    scores, usage = await asyncio.to_thread(evaluate, bench._queries_by_id[task.task_id], output, config)
    return {"type": "WideSearchVerifier", "judge_revision": REVISION, "scores": _scores(scores)}, usage


class WebResearchEnvironment:
    graders = {"browsecomp": browse_grade, "deepsearchqa": deep_grade, "widesearch": wide_grade}
    task_environments = tuple(graders)
    requires_host_judge = True

    def __init__(self, services):
        self.benchmarks = [b for b in services.native_benchmarks if b.name in self.graders]
        self.gold = services.config.get("gold_checksums", {})
        self.tasks = {}
        self.sequence = count(1)
        self.failed_attempts = count(1)
        self.evidence_directory = Path(services.directory) / "environment-web-research"

    def prepare(self, tasks):
        for task in tasks:
            matches = [
                b for b in self.benchmarks if b.name == task.env and b._tasks_by_id.get(task.task_id) == task
            ]
            if len(matches) != 1:
                raise ValueError("Web task must belong to exactly one frozen benchmark")
            bench = matches[0]
            if bench.name == "widesearch" and (
                not self.gold.get(task.task_id)
                or bench._rows_by_id[task.task_id].get("_gold_sha256") != self.gold[task.task_id]
            ):
                raise ValueError("WideSearch private reference differs from the frozen release")
            if bench.name == "deepsearchqa" and bench.config.get("judge") != {
                "provider": "openai",
                "llm": {"model_name": "deepseek-flash"},
            }:
                raise ValueError("DeepSearchQA requires its explicitly declared custom judge profile")
            self.tasks[task.task_id] = (task, bench)
        return {
            "tasks": len(self.tasks),
            "judge_model": "deepseek-flash",
            "role": "independent host",
            "retrieval": "Bing RSS with FlashRSI public page reader",
            "model_calls": 0,
        }

    async def run(self, agent, task, *, host_judge):
        frozen, bench = self.tasks[task.task_id]
        if task != frozen:
            raise ValueError("Web task changed since preparation")
        archived = archived_public_tools.get()
        tools = archived(task) if archived else PublicSearchTools(task)
        try:
            row = await run_with_tools(agent, task.question, tools)
            if row.status != "finished" or not row.output.strip():
                raise ValueError("Missing finished web research answer")
            if not any(op["result"].get("matches") for op in tools.records):
                raise ValueError("No successful public search result in this trajectory")
        except Exception:
            if archived is None and tools.records:
                self.evidence_directory.mkdir(mode=0o700, exist_ok=True)
                write_json(self.evidence_directory / f"failed-target-{next(self.failed_attempts):06d}.json", {
                    "status": "failed_before_native_grading",
                    **tools.identity,
                    "task_sha256": task.metadata["task_checksum"],
                    "snapshot_id": agent.snapshot.id,
                    "operations": tools.records,
                })
            raise
        key = f"{bench.name}-{next(self.sequence)}"
        with role_relay({"judge": host_judge}, key) as (roles, calls, errors):
            llm = {k: roles["judge"][k] for k in ("model_name", "api_key", "base_url")}
            event, usage = await self.graders[bench.name](
                bench, task, row.output, {"llm": llm, "timeout": 120, "max_retries": 0}
            )
            if errors:
                raise ValueError("Native web research judge request failed")
            event.update(
                judge_calls=calls["judge"],
                judge_model=llm["model_name"],
                task_id=task.task_id,
                task_checksum=task.metadata["task_checksum"],
                snapshot_id=agent.snapshot.id,
            )
        receipt = {"type": "PublicWebRetrieval", **tools.identity, "operations": tools.records}
        return replace(
            row, messages=(*row.messages, receipt, event), usage={**row.usage, "benchmark_judge": usage}
        )


SPEC = PluginSpec(
    "web-research-native",
    "environment",
    WebResearchEnvironment,
    (),
    ("T1",),
    ("S4",),
    ("frozen_task_assets", "utility_oracle"),
    scope="Public retrieval and native grading with a separate judge",
)
