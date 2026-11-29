"""Use the bounded workbook tools with the author-released RSE SpreadsheetBench scorer."""

import asyncio
from dataclasses import replace
from itertools import count
from pathlib import Path
import re

from trustrsi.benchmarks.spreadsheet_grading import digest, is_local_formula, load_scorer, local_image, recalc
from trustrsi.core.plugins import PluginSpec
from trustrsi.integrations.flashrsi.runtime.tools import run_with_tools
from trustrsi.provider import write_json

from .spreadsheetbench2 import WorkbookTools


class RSEWorkbookTools(WorkbookTools):
    system_prompt = ("Inspect the supplied workbook using the workbook tools. Make only the edits needed "
                     "for the task. Read ranges narrowly, verify changes, and call workbook_submit "
                     "before answering. The scorer uses the submitted workbook.")
    claude_prompt = system_prompt + " Use the task MCP tools directly."

    def call(self, body):
        edits = body["arguments"].get("edits")
        if (
            body["name"] == "workbook_edit" and not self.submitted and len(self.records) < self.MAX_OPERATIONS
            and isinstance(edits, list)
            and any(isinstance(edit, dict) and not is_local_formula(edit.get("value")) for edit in edits)
        ):
            result = {"error": "Use only local formulas from the workbook calculation profile"}
            self.records.append({"type": "WorkbookTool", **body, "result": result})
            return result
        return super().call(body)


class RSEWorkbookEnvironment:
    task_environments = ("rse-spreadsheetbench-verified",)

    def __init__(self, services):
        self.benchmarks = [b for b in services.native_benchmarks if b.name in self.task_environments]
        self.root = Path(services.directory) / "environment-rse-workbook"
        self.config = services.config
        self.tasks = {}
        self.sequence = count(1)

    def prepare(self, tasks):
        from trustrsi.benchmarks.rse_spreadsheet import SCORER_SHA256

        self.scorer_sha = SCORER_SHA256
        self.image = self.config["image"]
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", self.image) or local_image(self.image) != self.image:
            raise ValueError("RSE needs the immutable local LibreOffice image")
        self.compare = load_scorer(Path(self.config["scorer"]).resolve(), self.scorer_sha)
        for task in tasks:
            benchmark, = [b for b in self.benchmarks if b.tasks.get(task.task_id) == task]
            episode = benchmark.inputs[task.task_id]
            (path,) = episode["assets"].values()
            if path.suffix != ".xlsx" or not re.fullmatch(r"[A-Z]+[1-9][0-9]*", episode["target"]["answer_position"]):
                raise ValueError("This runtime requires one XLSX workbook and a single-cell scoring target")
            key = task.task_id, task.metadata["task_checksum"]
            self.tasks[key] = task, episode, path, digest(path)
        return {"tasks": len(self.tasks), "model_calls": 0, "grade_image": self.image,
                "scorer_sha256": self.scorer_sha, "scope": "Author workbook and binary target-cell verdict"}

    async def run(self, agent, task):
        checksum = task.metadata["task_checksum"]
        expected, episode, source, source_sha = self.tasks[task.task_id, checksum]
        if task != expected or digest(source) != source_sha or digest(episode["golden"]) != episode["golden"].stem:
            raise ValueError("The runtime workbook differs from its frozen task")
        directory = self.root / f"{next(self.sequence):06d}"
        directory.mkdir(parents=True, mode=0o700)
        identity = {"task_id": task.task_id, "task_checksum": checksum, "input_workbook_sha256": source_sha}
        tools = RSEWorkbookTools(source, directory / "submission.xlsx", identity)
        result = await run_with_tools(agent, task.question, tools)
        if result.status != "finished" or not tools.submitted:
            write_json(directory / "execution.json", {"status": "incomplete", **identity, "tools": tools.records})
            raise ValueError("RSE workbook task needs a finished native run and an explicit submission")
        scored = await asyncio.to_thread(recalc, tools.output, directory / "recalculated", self.image)
        passed, _ = await asyncio.to_thread(self.compare, episode["golden"], scored,
                                           episode["instruction_type"], episode["target"]["answer_position"])
        if type(passed) is not bool:
            raise ValueError("The pinned RSE scorer did not return a binary verdict")
        event = {"type": "RSEWorkbookVerifier", **identity, "scorer_sha256": self.scorer_sha,
                 "workbook_sha256": digest(scored), "submission_sha256": digest(tools.output),
                 "snapshot_id": agent.snapshot.id, "artifact": str(scored), "passed": passed,
                 "edited": tools.edited, "judge_image": self.image}
        write_json(directory / "execution.json", {"status": "completed", "verifier": event, "tools": tools.records})
        return replace(result, messages=(*result.messages, *tools.records, event))


SPEC = PluginSpec(
    "rse-workbook-native", "environment", RSEWorkbookEnvironment, ("A05",), ("T1",), ("S4",),
    ("frozen_task_assets", "utility_oracle"),
    scope="Released RSE spreadsheet cases, bounded edits and isolated LibreOffice judging",
    optional_dependencies=("openpyxl",),
)
