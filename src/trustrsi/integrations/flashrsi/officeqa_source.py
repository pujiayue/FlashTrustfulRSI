"""Preserve native OfficeQA-Pro source evidence before repairing an RRSI digest."""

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


class OfficeQASourceArchive:
    auxiliary = ()

    def __init__(self, run, recipe):
        benchmark = create_benchmark(recipe["source"])
        tasks = {task.task_id: task for split, rows in benchmark.load().items()
                 if split in ("train", "dev") for task in rows}
        environment, = recipe["environments"]
        corpus = OfficeQACorpusEnvironment(SimpleNamespace(config=environment))
        corpus.prepare(tuple(tasks.values()))
        self.calls = Counter(name.rsplit("-", 1)[0] for name, *_ in settled(
            run, "chat", "https://api.deepseek.com/chat/completions") if name.startswith("source-"))
        archives = [(p, row) for p in sorted((run / "trust/native/trajectories").glob("*.json"))
                    for row in _read(p).get("trajectories", ())]
        invocations = sorted((run / "invocations").glob("source-*"))
        if not archives or len(archives) != len(invocations):
            raise ValueError("Expected a complete native OfficeQA source prefix")
        self.proofs = []
        self.ready = deque()
        for folder, (trace, row) in zip(invocations, archives, strict=True):
            files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
            inputs, process, result = map(_read, files)
            raw = result["document"]
            task = tasks[row["task"]["task_id"]]
            attribution, *native, retrieval = row["messages"]
            snapshot = inputs["snapshot_id"]
            if (
                signature(inputs) != result["input_sha256"] or process["returncode"] or process["wire_errors"]
                or process["inference_calls"] != self.calls[folder.name] or not self.calls[folder.name]
                or attribution["snapshot_id"] != snapshot or inputs["original_prompt"] != task.question
                or row["task"] != native_adapter.records.task_record(task)
                or native != raw["messages"] or row["output"] != raw["output"]
                or raw["status"] != row["status"] or row["status"] != "finished"
            ):
                raise ValueError("OfficeQA source execution does not match its native request")
            tools = CorpusTools(corpus.docs, task.task_id)
            if retrieval["type"] != "OfficeQACorpus" or any(retrieval[k] != v for k, v in tools.identity.items()):
                raise ValueError("OfficeQA archive points to a different corpus")
            for operation in retrieval["operations"]:
                if tools.call({"name": operation["tool"], "arguments": operation["arguments"]}) != operation["result"]:
                    raise ValueError("OfficeQA corpus operation did not reproduce")
            rollout = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
            graded, = benchmark.grade((rollout,))
            if graded.metrics != row["metrics"]:
                raise ValueError("OfficeQA source score did not reproduce")
            self.ready.append((snapshot, task, graded))
            self.proofs.append({"task": task.task_id, "scores": dict(graded.metrics),
                                "corpus_operations": len(tools.records),
                                "witnesses": {str(p.relative_to(run)): digest(p) for p in (*files, trace)}})

    def confirm_paid_invocation(self, folder, process, count):
        if self.calls.pop(folder.name, 0) != count or count <= 0:
            raise ValueError("Unexpected original OfficeQA source request count")


class OfficeQADigestPrefix(InvocationPrefix):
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

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return bind_web_episode_replay(self.archived.ready, runtime)

    def verify_history(self, directory):
        if self.archived.ready:
            raise ValueError("Native OfficeQA source replay did not consume its sealed records")
        super().verify_history(directory)
        write_json(directory / "continued-officeqa-digest.json", {
            "source": str(self.source), "source_episodes": self.archived.proofs,
            "digest": next(iter(self.tails.values())).witness,
        })
