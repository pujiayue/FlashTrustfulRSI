"""Preserve native OfficeQA-Pro source evidence before repairing a worker reply."""

from collections import Counter, deque
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .officeqa import CorpusTools, OfficeQACorpusEnvironment
from .web_research_receipts import bind_web_episode_replay


def _read(path):
    return json.loads(path.read_bytes())


def verify_officeqa_rollout(corpus, benchmark, task, row, folder, calls):
    files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, files)
    raw = result["document"]
    attribution, *native, retrieval = row["messages"]
    snapshot = inputs["snapshot_id"]
    if (
        signature(inputs) != result["input_sha256"] or process["returncode"] or process.get("wire_errors")
        or process["inference_calls"] != calls or not calls
        or attribution["snapshot_id"] != snapshot or inputs["original_prompt"] != task.question
        or row["task"] != native_adapter.records.task_record(task)
        or native != raw["messages"] or row["output"] != raw["output"]
        or raw["status"] != row["status"] or row["status"] != "finished"
    ):
        raise ValueError("OfficeQA execution does not match its native request")
    operation_count = verify_corpus_operations(corpus, task, retrieval)
    rollout = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
    graded, = benchmark.grade((rollout,))
    if graded.metrics != row["metrics"]:
        raise ValueError("OfficeQA source score did not reproduce")
    return snapshot, graded, files, operation_count


def verify_corpus_operations(corpus, task, retrieval):
    """Check the recorded document source and reproduce its read-only tool results."""
    tools = CorpusTools(corpus.docs, task.task_id)
    if retrieval["type"] != "OfficeQACorpus" or any(retrieval[k] != v for k, v in tools.identity.items()):
        raise ValueError("OfficeQA archive points to a different corpus")
    for operation in retrieval["operations"]:
        if tools.call({"name": operation["tool"], "arguments": operation["arguments"]}) != operation["result"]:
            raise ValueError("OfficeQA corpus operation did not reproduce")
    return len(tools.records)


class OfficeQASourceArchive:
    auxiliary = ()

    def __init__(self, run, recipe, *, rejected=None):
        benchmark = create_benchmark(recipe["source"])
        tasks = {task.task_id: task for split, rows in benchmark.load().items()
                 if split in ("train", "dev") for task in rows}
        environment, = recipe["environments"]
        corpus = OfficeQACorpusEnvironment(SimpleNamespace(config=environment))
        corpus.prepare(tuple(tasks.values()))
        transport, endpoint = (
            ("messages", "https://api.deepseek.com/anthropic/v1/messages") if recipe["harness"] == "claude_code"
            else ("chat", "https://api.deepseek.com/chat/completions")
        )
        self.calls = Counter(name.rsplit("-", 1)[0] for name, *_ in settled(
            run, transport, endpoint, witnessed_rejection=rejected)
            if name.startswith("source-"))
        archives = [(p, row) for p in sorted((run / "trust/native/trajectories").glob("*.json"))
                    for row in _read(p).get("trajectories", ())]
        invocations = sorted((run / "invocations").glob("source-*"))
        if not archives or len(archives) != len(invocations):
            raise ValueError("Expected a complete native OfficeQA source prefix")
        self.proofs = []
        self.ready = deque()
        for folder, (trace, row) in zip(invocations, archives, strict=True):
            task = tasks[row["task"]["task_id"]]
            snapshot, graded, files, operations = verify_officeqa_rollout(
                corpus, benchmark, task, row, folder, self.calls[folder.name]
            )
            self.ready.append((snapshot, task, graded))
            self.proofs.append({"task": task.task_id, "scores": dict(graded.metrics),
                                "corpus_operations": operations,
                                "witnesses": {str(p.relative_to(run)): digest(p) for p in (*files, trace)}})

    def confirm_paid_invocation(self, folder, process, count):
        if self.calls.pop(folder.name, 0) != count or count <= 0:
            raise ValueError("Unexpected original OfficeQA source request count")


class _OfficeQAReplyPrefix(InvocationPrefix):
    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return bind_web_episode_replay(self.archived.ready, runtime)

    def record_history(self, directory, filename, **witness):
        if self.archived.ready:
            raise ValueError("Native OfficeQA source replay did not consume its sealed records")
        super().verify_history(directory)
        write_json(directory / filename, {
            "source": str(self.source), "source_episodes": self.archived.proofs, **witness,
        })


class OfficeQADigestPrefix(_OfficeQAReplyPrefix):
    """Reuse source episodes and ask only for the rejected digest to be rewritten."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        old = _read(run / "manifest.json")
        if (
            set(binding) != {"directory", "manifest_sha256", "officeqa_digest_prefix", "digest_evidence_rejection"}
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("officeqa_pro", "rrsi", "hermes")
            or old["runs_formal_eval"] is not False or digest(run / "manifest.json") != binding["manifest_sha256"]
            or _read(run / "status.json")["error"] != "RRSI digest invalid: digest exceeds 6000 characters"
        ):
            raise ValueError("Expected a sealed OfficeQA-Pro RRSI digest length rejection")
        self.archived = OfficeQASourceArchive(run, old)
        super().__init__(binding, recipe, image, upstream, archived_source=self.archived)
        if self.archived.calls:
            raise ValueError("Missing OfficeQA source request evidence")

    def verify_history(self, directory):
        self.record_history(directory, "continued-officeqa-digest.json", digest=next(iter(self.tails.values())).witness)


class OfficeQAEditorPrefix(_OfficeQAReplyPrefix):
    """Regrade completed corpus work and resume the clipped native editor."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        scope = old["source"]["name"], old["algorithm"]["name"], old["harness"]
        expected = {
            ("officeqa_pro", "ahe", "openclaw"): ("worker-000004", "0021", "[AHE: evolve]"),
            ("officeqa_pro", "modular_rsi", "hermes"): ("worker-000002", "0022", "[ModularRSI: edit]"),
        }
        if scope not in expected:
            raise ValueError("Unsupported original OfficeQA editor interruption")
        name, rejected, marker = expected[scope]
        if (
            set(binding) != {"directory", "manifest_sha256", "officeqa_editor_prefix", "editor_rejection"}
            or binding["editor_rejection"] != name or digest(manifest) != binding["manifest_sha256"]
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or not _read(run / "invocations" / name / "input.json")["prompt"].startswith(marker)
        ):
            raise ValueError("Expected the witnessed OfficeQA editor interruption")
        self.archived = OfficeQASourceArchive(run, old, rejected=f"{name}-{rejected}")
        super().__init__(binding, recipe, image, upstream, archived_source=self.archived)
        tail, = self.tails.values()
        if self.archived.calls or len(self.archived.proofs) != 2:
            raise ValueError("Expected exactly two verified OfficeQA source episodes")
        if marker == "[AHE: evolve]":
            if tail.remaining != 2 or tail.edits:
                raise ValueError("Expected an untouched original AHE editor checkout")
            tail.withhold_full_file_writes()
        elif (tail.remaining != 1 or tail.edits.keys() != {"runtime/hermes_native/loop.py"}
              or tail.native_tools or not tail.truncated):
            raise ValueError("Expected a clipped final response with a sealed Hermes runtime edit")
        self.editor = tail.receipt

    def verify_history(self, directory):
        self.record_history(directory, "continued-officeqa-editor.json", editor=self.editor)


class OfficeQAReviewPrefix(_OfficeQAReplyPrefix):
    """Reuse native corpus operations and restore the archived review object."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        if (
            set(binding) != {"directory", "manifest_sha256", "officeqa_review_prefix", "worker_reply_repair"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != ("officeqa_pro", "modular_rsi", "claude_code")
            or old["scope"] != "development_only" or old["formal_data_used"]
            or binding["worker_reply_repair"]["rule"] != "trailing_review_comma"
        ):
            raise ValueError("Expected the original OfficeQA modular review interruption")
        self.archived = OfficeQASourceArchive(run, old)
        super().__init__(binding, recipe, image, upstream, archived_source=self.archived)
        if self.archived.calls:
            raise ValueError("Missing original OfficeQA Messages receipts")

    def verify_history(self, directory):
        self.record_history(directory, "continued-officeqa-review.json")
