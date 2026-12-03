"""Continue the admitted GEPA workbook run after its unbilled request stop."""

from dataclasses import replace
from pathlib import Path

from trustrsi.evidence.final_answer import SourceBudgetTail
from trustrsi.evidence.invocation_prefix import settled_spend
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .spreadsheetbench2_receipts import (
    _CHAT, _read, _snapshot_invocation, _SpreadsheetSourceArchive, verify_workbook_observations,
)
from .spreadsheet_source_budget import _require


class SpreadsheetGepaBudgetPrefix:
    """Revalidate native workbook grades, then replay only the unfinished turn prefix."""

    replay_worker_invocations = False

    def __init__(self, binding, recipe, image, upstream):
        self.source = source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        original = _read(manifest)
        _require(
            set(binding) == {"directory", "manifest_sha256", "spreadsheet_gepa_budget_prefix"}
            and digest(manifest) == binding["manifest_sha256"]
            and original["image"] == image and original["upstream_commit"] == upstream
            and (original["algorithm"]["name"], original["harness"], original["source"]["name"])
            == ("gepa", "miniagent", "spreadsheetbench2")
            and original["worker"]["type"] == "llm" and original["model"] == "deepseek-flash"
            and original["scope"] == "development_only" and not original["formal_data_used"] and not original["runs_formal_eval"]
            and not original.get("invocation_prefix") and not original.get("resume_from")
            and not (source / "trust/selection.json").exists()
            and _read(source / "status.json")["status"] == "failed"
            and all(original.get(k) == v for k, v in recipe.items() if k not in ("invocation_prefix", "budget")),
            "Expected a sealed development GEPA MiniAgent workbook failure",
        )
        before, after = original["budget"], recipe["budget"]
        _require(before["requests"] == 285 and type(after["requests"]) is int
                 and 0 < after["requests"] - before["requests"] <= 240
                 and {**before, "requests": after["requests"]} == after,
                 "Only the verified workbook request allotment may increase")
        calls = tuple(settled(source, "chat", _CHAT))
        self.usage = dict(requests=len(calls), input_tokens=sum(r[3] for r in calls),
                          output_tokens=sum(r[4] for r in calls))
        _require(len(calls) == before["requests"] and self.usage["input_tokens"] < before["input_tokens"]
                 and self.usage["output_tokens"] + before["per_call_output"] <= before["output_tokens"],
                 "The original workbook run did not stop solely at its request ceiling")
        self.spent = settled_spend(source, len(calls))
        self.workers = {key: (question, reply) for key, question, reply, *_ in calls if key.startswith("text-worker-")}
        self.worker_ids = frozenset(self.workers)
        _require(list(self.workers) == [f"text-worker-{i:08d}" for i in range(1, 5)],
                 "Expected the four original GEPA optimization replies")
        filenames = [p.name for p in sorted((source / "trust/native/trajectories").glob("*.json"))
                     if _read(p).get("trajectories")]
        self.archive = _SpreadsheetSourceArchive(source, original, filenames, None, 9)
        folder = source / "invocations/source-000010"
        inputs = _read(folder / "input.json")
        files, _, process, result = _snapshot_invocation(source, "source", inputs["snapshot_id"], ordinal=10)
        receipt = source / "environment-spreadsheetbench2/000010.json"
        terminal = _read(receipt)
        _require(process["inference_calls"] == 25
                 and "'message': 'BudgetExceeded'" in result["native_result"]["stop_reason"]
                 and terminal["status"] == "failed" and terminal["submission"] is None
                 and {row["name"] for row in terminal["tools"]}
                 == {"workbook_read", "workbook_scan_errors", "workbook_sheets"},
                 "Expected the settled workbook reads before the first unbilled request")
        benchmark = create_benchmark(original["source"])
        splits = benchmark.load()
        (task,) = (t for split in ("train", "dev") for t in splits[split] if t.task_id == terminal["task_id"])
        source_prompt = task.question.split("\n\nSpreadsheetBench2 task environment:", 1)[0]
        _require(task.metadata["task_checksum"] == terminal["task_checksum"] and source_prompt == inputs["prompt"],
                 "Spreadsheet continuation changed the frozen task")
        verify_workbook_observations(Path(task.env) / "environment/input.xlsx", terminal["tools"],
                                     legacy_operation_hint=True)
        self.inputs, self.task = inputs, task
        self.miniagent_prefix = self
        self.tail = SourceBudgetTail(source, folder, 24, environment=inputs["environment"], live_invocation="source-000001")
        self.tails = {"source-000001": self.tail}
        self.witness = {str(p.relative_to(source)): digest(p) for p in (*files, receipt)}

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.workers, self.worker_ids)

    def bind(self, runtime):
        async def next_task(agent, task):
            _require(self.tail.resumed or (task == self.task and agent.snapshot.id == self.inputs["snapshot_id"]),
                     "Spreadsheet continuation changed its task or snapshot")
            return await runtime(agent, task)

        return self.archive.bind(next_task)

    def take(self, output, payload):
        if output.name in self.tails:
            config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
            _require({**payload, "config": config} == self.inputs,
                     "Spreadsheet continuation changed the native workload")

    def verify_history(self, directory):
        archived = _read(self.source / "trust/events.json")
        current = _read(directory / "events.json")
        _require(not self.workers and not self.archive.ready and self.tail.resumed
                 and current[:len(archived)] == archived, "Workbook continuation diverged from the original history")
        write_json(directory / "continued-spreadsheet-gepa-budget.json", {
            "source": str(self.source), "reused_grades": self.archive.proofs,
            "boundary_files": self.witness, "model_calls_in_replay": 0,
        })
