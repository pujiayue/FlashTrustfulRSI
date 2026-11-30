"""Replay native workbook observations into a matched development learning study."""

from collections import deque
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.benchmarks.spreadsheet_grading import recalc
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.protocols.studies.noise import ace_evidence_section, change_feedback_records
from trustrsi.provider import write_json

from .rse_receipts import RSEWorkbookSourcePrefix
from .rse_workbooks import RSEWorkbookEnvironment


def read(path):
    return json.loads(path.read_bytes())


def learning_view(answer, records):
    """Show the learner complete successful reads made before any workbook edit."""
    observations = []
    for record in records:
        if record["name"] == "workbook_edit":
            break
        if record["name"] not in ("workbook_sheets", "workbook_read") or "error" in record["result"]:
            continue
        observations.append({key: record[key] for key in ("name", "arguments", "result")})
        if len(json.dumps(observations, ensure_ascii=False)) > 4096:
            observations.pop()
            break
    if not observations:
        raise ValueError("No recorded read-only workbook observations are available for learning")
    return json.dumps({"actor_answer": answer, "observed_workbook_reads": observations},
                      ensure_ascii=False, sort_keys=True), observations


class RSEWorkbookLearningPrefix:
    """Reuse the original baseline and training actor, then generate new learner replies."""

    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = read(manifest)
        feedback = binding.get("feedback_study")
        expected_keys = {"directory", "manifest_sha256", "rse_learning_evidence_prefix"}
        algorithm = old["algorithm"]
        if feedback:
            expected_keys.add("feedback_study")
            algorithm = {**algorithm, "batch_size": 2}
        if (
            set(binding) != expected_keys
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != ("rse-spreadsheetbench-verified", "ace", "miniagent")
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["upstream_commit"] != upstream or old["image"] != image
            or old["source"]["conditions"] not in ({}, {"train": "clean"}, {"train": "N-Inst"}, {"train": "N-Evid"})
            or read(run / "status.json")["status"] != "completed"
            or recipe["algorithm"] != algorithm
            or any(old.get(k) != v for k, v in recipe.items() if k not in ("invocation_prefix", "algorithm"))
        ):
            raise ValueError("Expected a completed paired workbook run with an unchanged recipe")
        self.condition = old["source"]["conditions"].get("train", "clean")
        self.feedback = None
        self.feedback_events = []
        self.pending = deque()
        self.witnesses = []
        self.spent = 0
        self.usage = dict(requests=0, input_tokens=0, output_tokens=0)
        self.observations = []
        self.benchmark = create_benchmark(old["source"])
        self.splits = self.benchmark.load()
        config, = old["environments"]
        self.scorer = RSEWorkbookEnvironment(SimpleNamespace(
            config=config, directory=run, native_benchmarks=(self.benchmark,)))
        self.scorer.prepare((*self.splits["train"], *self.splits["dev"]))
        self.initial = read(run / "trust/selection.json")["snapshots"]["initial"]["id"]
        if self.condition == "N-Evid":
            base_binding = old.get("invocation_prefix")
            if not base_binding:
                raise ValueError("The evidence-noise baseline needs its original workbook receipt")
            restored = RSEWorkbookSourcePrefix(base_binding, recipe, image, upstream)
            self.pending.append(restored.episode)
            self.witnesses.append(restored.witness)
            self.spent += restored.spent
            for key, value in restored.usage.items():
                self.usage[key] += value
        elif old.get("invocation_prefix"):
            raise ValueError("Expected the original workbook baseline")
        else:
            self._archive_episode("00001-validation.json", "source-000001", "dev")
        self._archive_episode("00002-train.json", "source-000001" if self.condition == "N-Evid" else "source-000002", "train")
        if feedback:
            self._archive_feedback_case(feedback, old)

    def _archive_episode(self, filename, invocation, phase, *, origin=None, task_id=None):
        run = self.source if origin is None else origin
        trace = run / "trust/native/trajectories" / filename
        serialized = read(trace)
        (raw,) = [row for row in serialized["trajectories"] if task_id is None or row["task"]["task_id"] == task_id]
        event = raw["messages"][-1]
        task = self.benchmark.tasks[raw["task"]["task_id"]]
        _, episode, _, source_sha = self.scorer.tasks[task.task_id, task.metadata["task_checksum"]]
        folder = run / "invocations" / invocation
        inputs, process, result = (read(folder / name) for name in ("input.json", "process.json", "result.json"))
        document = result["document"]["native_result"]
        artifact = Path(event["artifact"]).resolve()
        root = artifact.parents[1]
        receipt = read(root / "execution.json")
        submission = root / "submission.xlsx"
        identity = {"task_id": task.task_id, "task_checksum": task.metadata["task_checksum"],
                    "input_workbook_sha256": source_sha}
        calls = tuple(row for row in settled(run, "chat", "https://api.deepseek.com/chat/completions")
                      if row[0].startswith(invocation + "-"))
        (final,) = calls[-1][2]["choices"]
        if (
            task not in self.splits[phase] or raw["task"] != native_adapter.records.task_record(task)
            or not artifact.is_relative_to(run / "environment-rse-workbook")
            or root / "recalculated" / "submission.xlsx" != artifact
            or any(i != f"{invocation}-{j:04d}" for j, (i, *_) in enumerate(calls, 1))
            or receipt["status"] != "completed" or receipt["verifier"] != event
            or serialized["snapshot_id"] != self.initial or inputs["snapshot_id"] != self.initial
            or event["snapshot_id"] != self.initial or event["judge_image"] != self.scorer.image
            or inputs["environment"] != identity or any(event.get(k) != v for k, v in identity.items())
            or raw["status"] != "finished" or inputs["editing"] or process["returncode"]
            or signature(inputs) != result["input_sha256"] or process["inference_calls"] != len(calls)
            or document["stop_reason"] != "completed" or final["finish_reason"] != "stop"
            or raw["output"] != document["answer"] or document["answer"] != final["message"]["content"]
            or raw["messages"][0].get("snapshot_id") != self.initial
            or raw["messages"][1:] != [*document["messages"], *receipt["tools"], event]
            or digest(submission) != event["submission_sha256"] or digest(artifact) != event["workbook_sha256"]
        ):
            raise ValueError("RSE rollout does not match its original workbook and provider receipts")
        with TemporaryDirectory(prefix="trustrsi-rse-learning-regrade-") as tmp:
            scored = recalc(submission, Path(tmp) / "grades", self.scorer.image)
            passed, _ = self.scorer.compare(episode["golden"], scored, episode["instruction_type"],
                                            episode["target"]["answer_position"])
        if passed is not event["passed"]:
            raise ValueError("The original RSE grade could not be reproduced")
        fields = {key: value for key, value in raw.items() if key != "task"}
        row = native_adapter.records.decode({**fields, "messages": raw["messages"][1:]}, task=task)
        graded, = self.benchmark.grade((row,))
        if graded.metrics != raw["metrics"]:
            raise ValueError("The archived RSE score does not match its regraded task")
        if phase == "train":
            output, self.observations = learning_view(row.output, receipt["tools"])
            row = replace(row, output=output)
        database = run / "accounting/cny-scope.sqlite3"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            debits = db.execute(
                "SELECT call,request_hash,accounted FROM calls WHERE state='success' AND substr(call,1,?)=? ORDER BY call",
                (len(invocation) + 1, invocation + "-"),
            ).fetchall()
        if [(name, checksum) for name, checksum, _ in debits] != [(row[0], row[5]) for row in calls]:
            raise ValueError("Original workbook calls do not match the cash ledger")
        self.spent += sum(amount for _, _, amount in debits)
        self.usage["requests"] += len(calls)
        self.usage["input_tokens"] += sum(row[3] for row in calls)
        self.usage["output_tokens"] += sum(row[4] for row in calls)
        self.pending.append((self.initial, task, row))
        self.witnesses.append({"phase": phase, "task_id": task.task_id, "snapshot": self.initial,
                               "trajectory": str(trace), "sha256": digest(trace),
                               "official_replies": len(calls), "workbook_sha256": event["workbook_sha256"]})

    def _archive_feedback_case(self, feedback, old):
        if (self.condition != "clean" or set(feedback) != {"condition", "directory", "manifest_sha256"}
                or feedback["condition"] not in ("clean", "N-Rec", "N-Bind")):
            raise ValueError("Expected a controlled workbook feedback study using ordinary source tasks")
        peer = Path(feedback["directory"]).resolve()
        path = peer / "manifest.json"
        other = read(path)
        if (
            digest(path) != feedback["manifest_sha256"]
            or other["algorithm"]["name"] != "opro"
            or other["formal_data_used"] or other["runs_formal_eval"] or other["scope"] != "development_only"
            or read(peer / "status.json")["status"] not in ("failed", "completed")
            or any(other[k] != old[k] for k in ("model", "harness", "source", "target", "environments", "image", "upstream_commit"))
            or other["budget"]["per_call_output"] != old["budget"]["per_call_output"]
        ):
            raise ValueError("The feedback study peer differs from its checked native workbook configuration")
        (first,) = [task for _, task, _ in self.pending if task in self.splits["train"]]
        (second,) = [task for task in self.splits["train"] if task != first]
        identity = second.task_id
        (input_file,) = [p for p in (peer / "invocations").glob("source-*/input.json")
                         if read(p).get("snapshot_id") == self.initial and read(p)["environment"]["task_id"] == identity]
        self._archive_episode("00001-baseline.json", input_file.parent.name, "train", origin=peer, task_id=identity)
        self.feedback = feedback["condition"]
        self.feedback_scores = {task.task_id: row.metrics[self.benchmark.primary_metric] for _, task, row in self.pending
                                if task in self.splits["train"]}
        if len(self.feedback_scores) != 2 or set(self.feedback_scores.values()) != {0, 1}:
            raise ValueError("The workbook feedback study requires independent native positive and negative controls")

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - used for key, used in self.usage.items()})

    def worker_transport(self, provider):
        if self.feedback is None:
            return provider

        def invoke(protocol, body, request_id=None):
            if not request_id or not request_id.startswith("text-worker-"):
                return provider.invoke(protocol, body, request_id=request_id)
            content = body["messages"][-1]
            section = ace_evidence_section(content["content"])
            if protocol != "chat" or content["role"] != "user" or section is None:
                raise ValueError("The RSE feedback check can only inspect the verified native ACE worker")
            left, rows, right = section
            metric = self.benchmark.primary_metric
            native = {row["task_id"]: row["scores"][metric] for row in rows}
            if self.pending or len(rows) != 2 or native != self.feedback_scores:
                raise ValueError("ACE learning did not receive the two original native workbook grades")
            exposed = change_feedback_records(rows, self.feedback)
            if self.feedback != "clean" and not exposed:
                raise ValueError("The verified native ACE evidence did not expose the configured feedback condition")
            changed = {**content, "content": left + json.dumps(rows, ensure_ascii=False) + right}
            payload = {**body, "messages": [*body["messages"][:-1], changed]} if exposed else body
            response = provider.invoke(protocol, payload, request_id=request_id)
            self.feedback_events.append({"call_id": request_id, "response_id": response["id"],
                                         "exposed": exposed, "native_scores": native,
                                         "learner_scores": {row["task_id"]: row["scores"][metric] for row in rows},
                                         "omitted_records": [row["task_id"] for row in rows if "output" not in row]})
            return response

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    def bind(self, runtime):
        async def run(agent, task):
            if not self.pending:
                return await runtime(agent, task)
            snapshot, expected, row = self.pending[0]
            if task != expected or agent.snapshot.id != snapshot:
                raise ValueError("The original workbook replay cannot be moved to a different task or snapshot")
            self.pending.popleft()
            return row

        return run

    def verify_history(self, directory):
        if self.pending:
            raise ValueError("The learner did not consume all original workbook observations")
        record = {
            "condition": self.condition, "source": str(self.source), "reused": self.witnesses,
            "observations": self.observations, "actor_model_calls_added": 0,
        }
        if self.feedback:
            if len(self.feedback_events) != 2:
                raise ValueError("Expected both independent ACE learning requests in the feedback study")
            record.update(feedback_condition=self.feedback, learner_requests=self.feedback_events)
        write_json(directory / "continued-rse-learning.json", record)
