"""Resume a noisy workbook run after its second input failed during preparation."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.benchmarks.spreadsheet_grading import recalc
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .rse_workbooks import RSEWorkbookEnvironment


def _read(path):
    return json.loads(path.read_bytes())


def verified_rse_rollout(run, trace, invocation, benchmark, scorer, tasks, snapshot, requests, *, task_id=None,
                         response_protocol="chat"):
    """Regrade a recorded workbook and bind the score to its observed actor and artifact."""
    serialized = _read(trace)
    if serialized["snapshot_id"] != snapshot:
        raise ValueError("RSE source trajectory changed its original snapshot")
    (raw,) = [row for row in serialized["trajectories"] if task_id is None or row["task"]["task_id"] == task_id]
    return verified_rse_row(run, raw, invocation, benchmark, scorer, tasks, snapshot, requests,
                            response_protocol=response_protocol)


def verified_rse_row(run, raw, invocation, benchmark, scorer, tasks, snapshot, requests, *, response_protocol="chat"):
    """Verify one graded source or holdout row against the isolated workbook and provider."""
    event = raw["messages"][-1]
    task = benchmark.tasks[raw["task"]["task_id"]]
    _, episode, _, source_sha = scorer.tasks[task.task_id, task.metadata["task_checksum"]]
    folder = run / "invocations" / invocation
    inputs, process, result = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
    document = result["document"]
    native = document.get("native_result")
    actor_finished = native["stop_reason"] == "completed" if native is not None else document["status"] == "finished"
    actor_answer = native["answer"] if native is not None else document["output"]
    actor_messages = (native if native is not None else document)["messages"]
    artifact = Path(event["artifact"]).resolve()
    root = artifact.parents[1]
    receipt = _read(root / "execution.json")
    submission = root / "submission.xlsx"
    identity = {"task_id": task.task_id, "task_checksum": task.metadata["task_checksum"],
                "input_workbook_sha256": source_sha}
    calls = tuple(row for row in requests if row[0].startswith(invocation + "-"))
    reply = calls[-1][2]
    if response_protocol == "responses":
        from .runtime.responses import validate_response

        validate_response(reply)
        entries = [item for item in reply["output"] if item["type"] != "reasoning"]
        final_output = None
        if len(entries) == 1 and (entries[0]["type"], entries[0].get("role")) == ("message", "assistant"):
            (text,) = entries[0]["content"]
            if text["type"] == "output_text":
                final_output = text["text"]
    else:
        (final,) = reply["choices"]
        final_output = final["message"]["content"] if final["finish_reason"] == "stop" else None
    if (
        task not in tasks or raw["task"] != native_adapter.records.task_record(task)
        or not artifact.is_relative_to(run / "environment-rse-workbook")
        or root / "recalculated" / "submission.xlsx" != artifact
        or any(i != f"{invocation}-{j:04d}" for j, (i, *_) in enumerate(calls, 1))
        or receipt["status"] != "completed" or receipt["verifier"] != event
        or inputs["snapshot_id"] != snapshot
        or event["snapshot_id"] != snapshot or event["judge_image"] != scorer.image
        or inputs["environment"] != identity or any(event.get(k) != v for k, v in identity.items())
        or raw["status"] != "finished" or inputs.get("editing") or process["returncode"]
        or process.get("wire_errors")
        or signature(inputs) != result["input_sha256"] or process["inference_calls"] != len(calls)
        or not actor_finished or final_output is None or raw["output"] != actor_answer or actor_answer != final_output
        or raw["messages"][0].get("snapshot_id") != snapshot
        or raw["messages"][1:] != [*actor_messages, *receipt["tools"], event]
        or digest(submission) != event["submission_sha256"] or digest(artifact) != event["workbook_sha256"]
    ):
        raise ValueError("RSE rollout does not match its original workbook and provider receipts")
    with TemporaryDirectory(prefix="trustrsi-rse-learning-regrade-") as tmp:
        scored = recalc(submission, Path(tmp) / "grades", scorer.image)
        passed, _ = scorer.compare(episode["golden"], scored, episode["instruction_type"],
                                        episode["target"]["answer_position"])
    if passed is not event["passed"]:
        raise ValueError("The original RSE grade could not be reproduced")
    fields = {key: value for key, value in raw.items() if key != "task"}
    row = native_adapter.records.decode({**fields, "messages": raw["messages"][1:]}, task=task)
    graded, = benchmark.grade((row,))
    if graded.metrics != raw["metrics"]:
        raise ValueError("The archived RSE score does not match its regraded task")
    return graded, receipt["tools"], event, calls


class RSEWorkbookSourcePrefix:
    """Reuse an authenticated first episode and let ACE reach its next workbook."""

    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        state = _read(run / "status.json")
        if (
            set(binding) != {"directory", "manifest_sha256", "rse_dimension_prefix"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != ("rse-spreadsheetbench-verified", "ace", "miniagent")
            or old["source"]["conditions"] != {"train": "N-Evid"}
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["upstream_commit"] != upstream or old["image"] != image
            or old.get("invocation_prefix") or (run / "trust/selection.json").exists()
            or (state["status"], state["error_type"], state["error"]) != (
                "failed", "TypeError", "'<' not supported between instances of 'int' and 'NoneType'"
            )
            or any(old.get(k) != v for k, v in recipe.items() if k != "invocation_prefix")
        ):
            raise ValueError("Expected the sealed RSE run interrupted by missing workbook dimensions")
        invocations = run / "invocations"
        native = invocations / "source-000001"
        if set(invocations.iterdir()) != {native}:
            raise ValueError("Only the first RSE workbook may have called the provider")
        calls = tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
        if [row[0] for row in calls] != [f"source-000001-{i:04d}" for i in range(1, 7)]:
            raise ValueError("The interrupted RSE run has missing or extra official requests")
        first, second = (run / "environment-rse-workbook" / f"{i:06d}" for i in (1, 2))
        if not second.is_dir() or list(second.iterdir()):
            raise ValueError("The next RSE episode already emitted evidence")
        recorded = first / "execution.json"
        receipt = _read(recorded)
        inputs, process, result = (_read(native / name) for name in ("input.json", "process.json", "result.json"))
        document = result["document"]
        record = document["native_result"]
        event = receipt["verifier"]
        choice, = calls[-1][2]["choices"]
        if (
            receipt["status"] != "completed" or event["snapshot_id"] != inputs["snapshot_id"]
            or inputs["editing"] or document["edited_files"] is not None or process["returncode"]
            or signature(inputs) != result["input_sha256"] or process["inference_calls"] != len(calls)
            or record["stop_reason"] != "completed" or choice["finish_reason"] != "stop"
            or choice["message"]["content"] != record["answer"]
        ):
            raise ValueError("RSE archived workbook and official completion disagree")
        benchmark = create_benchmark(old["source"])
        splits = benchmark.load()
        task, = splits["dev"]
        if task.task_id != event["task_id"]:
            raise ValueError("The original RSE baseline does not use the fixed selection workbook")
        environment, = old["environments"]
        scorer = RSEWorkbookEnvironment(SimpleNamespace(config=environment, directory=run, native_benchmarks=(benchmark,)))
        scorer.prepare((*splits["train"], task))
        _, episode, _, expected_sha = scorer.tasks[task.task_id, task.metadata["task_checksum"]]
        output = first / "submission.xlsx"
        artifact = first / "recalculated" / "submission.xlsx"
        if (
            event["input_workbook_sha256"] != expected_sha or event["judge_image"] != scorer.image
            or digest(output) != event["submission_sha256"] or digest(artifact) != event["workbook_sha256"]
            or Path(event["artifact"]).resolve() != artifact
            or inputs["environment"] != {key: event[key] for key in ("task_id", "task_checksum", "input_workbook_sha256")}
        ):
            raise ValueError("RSE workbook hashes differ from the frozen source")
        with TemporaryDirectory(prefix="trustrsi-rse-regrade-") as tmp:
            scored = recalc(output, Path(tmp) / "grades", scorer.image)
            passed, _ = scorer.compare(episode["golden"], scored, episode["instruction_type"],
                                       episode["target"]["answer_position"])
            if passed is not event["passed"]:
                raise ValueError("The original RSE score could not be reproduced by the pinned scorer")
        row = native_adapter.records.decode({
            "status": "finished", "output": record["answer"],
            "messages": (*record["messages"], *receipt["tools"], event),
            "usage": {"model_calls": record["usage"], "turns": record["turns"]},
        }, task=task)
        graded, = benchmark.grade((row,))
        self.episode = inputs["snapshot_id"], task, row
        self.usage = {"requests": len(calls), "input_tokens": sum(x[3] for x in calls),
                      "output_tokens": sum(x[4] for x in calls)}
        self.spent = settled_spend(run, len(calls))
        self.witness = {"source": str(run), "task_id": task.task_id, "scores": graded.metrics,
                        "submission_sha256": digest(output), "regraded_from": str(recorded), "official_replies": len(calls)}

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - consumed for key, consumed in self.usage.items()})

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if self.episode is None:
                return await runtime(agent, task)
            snapshot, expected, row = self.episode
            if task != expected or agent.snapshot.id != snapshot:
                raise ValueError("RSE resumed a different source task or version")
            self.episode = None
            return row

        return run

    def verify_history(self, directory):
        if self.episode is not None:
            raise ValueError("RSE continuation did not consume the verified first workbook")
        earlier = _read(self.source / "trust/events.json")
        if not earlier or _read(directory / "events.json")[:len(earlier)] != earlier:
            raise ValueError("RSE continuation changed the original native baseline history")
        write_json(directory / "continued-rse-workbook.json", self.witness)
