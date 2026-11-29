"""Recover the native LiveCode contrasts before normalizing an archived worker reply."""

import asyncio
from collections import deque
from hashlib import sha256
import json
from pathlib import Path
import re

from trustrsi.core.plugins import Services
from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.evidence.worker_reply import SealedWorkerReply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.integrations.livecode import LiveCodeEnvironment, score_code
from trustrsi.provider import write_json


_ENDPOINT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


class _RecordedContrasts:
    auxiliary = ()

    def __init__(self):
        self.episodes = deque()
        self.counts = {}
        self.proofs = []

    async def recover(self, run, specification):
        benchmark = create_benchmark(specification["source"])
        task, = benchmark.load()["train"]
        if task.task_id != "abc399_a":
            raise ValueError("Expected the sealed LiveCode string-processing task")
        (environment,) = specification["environments"]
        if environment["name"] != "livecode-stdin-runtime":
            raise ValueError("Expected the original pinned stdin environment")
        runtime = LiveCodeEnvironment(Services(run, None, environment))
        runtime.prepare((task,))
        provider = list(settled(run, "chat", _ENDPOINT))
        for number in (1, 2):
            await self._recover_episode(run, number, task, benchmark, runtime, provider)

    async def _recover_episode(self, run, number, task, benchmark, runtime, provider):
        name = f"source-{number:06d}"
        invocation = run / "invocations" / name
        input_path, output_path, process_path = (invocation / f for f in ("input.json", "result.json", "process.json"))
        trajectory = run / "trust/native/trajectories" / f"{number:05d}-contrast.json"
        score_path = run / "environment-livecode" / f"{number:06d}.json"
        inputs, output, process, selected, score = map(_read, (input_path, output_path, process_path, trajectory, score_path))
        archived, = selected["trajectories"]
        target = output["document"]
        requests = [row for row in provider if row[0].startswith(name + "-")]
        if not requests or [r[0] for r in requests] != [f"{name}-{i:04d}" for i in range(1, len(requests) + 1)]:
            raise ValueError(f"Missing original LiveCode target calls for {name}")
        final, = requests[-1][2]["choices"]
        content = final["message"]["content"]
        output_text = target["output"]
        fenced = re.fullmatch(r"\s*```(?:python)?\s*\n(.*?)\n```\s*", output_text, flags=re.S)
        code = fenced[1] if fenced else output_text
        event = score["event"]
        snapshot = inputs["snapshot_id"]
        header, *messages = archived["messages"]
        if (
            process["returncode"] or process["wire_errors"] or process["inference_calls"] != len(requests)
            or output["input_sha256"] != signature(inputs) or target["status"] != "finished"
            or final["finish_reason"] != "stop" or not content or not output_text.strip().endswith(content.strip())
            or score["snapshot_id"] != selected["snapshot_id"] or header["snapshot_id"] != snapshot
            or selected["snapshot_id"] != snapshot or not inputs.get("original_prompt", inputs["prompt"]).startswith(task.question)
            or archived["task"] != native_adapter.records.task_record(task) or archived["status"] != target["status"]
            or messages[:-1] != target["messages"] or messages[-1] != event or event["runtime"] != runtime.identity
            or archived["output"] != code or score["code"] != code or event["code_sha256"] != sha256(code.encode()).hexdigest()
        ):
            raise ValueError(f"LiveCode trace or grader evidence differs in {name}")
        regraded = await asyncio.to_thread(score_code, code, runtime.rows[task.task_id]["tests"],
                                           runtime.image, runtime.runtime, runtime.deps)
        if regraded != score["verifier"] or regraded["passed"] != event["passed"]:
            raise ValueError(f"LiveCode grader did not reproduce the archived verdict for {name}")
        row = native_adapter.records.decode({k: v for k, v in archived.items() if k != "task"}, task=task)
        (graded,) = benchmark.grade((row,))
        if graded.metrics != archived["metrics"]:
            raise ValueError(f"LiveCode native grade differs in {name}")
        self.episodes.append((snapshot, task, graded))
        self.counts[name] = len(requests)
        self.proofs.append({"invocation": name, "task_id": task.task_id, "verdict": regraded,
                            "hashes": {str(p.relative_to(run)): digest(p)
                                       for p in (input_path, output_path, process_path, trajectory, score_path)}})

    def confirm_paid_invocation(self, invocation, process, count):
        if process["returncode"] or process["wire_errors"] or self.counts.pop(invocation.name, None) != count:
            raise ValueError("Original LiveCode target receipts are incomplete")


class LiveCodeWorkerPrefix(InvocationPrefix):
    """Regrade two contrasts and accept one exact duplicate-JSON normalization."""

    @classmethod
    async def prepare(cls, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        original = _read(manifest)
        worker = "worker-000001"
        if (
            set(binding) != {"directory", "manifest_sha256", "livecode_worker_prefix"}
            or digest(manifest) != binding["manifest_sha256"]
            or (original["source"]["name"], original["algorithm"]["name"], original["harness"])
            != ("evoagentbench-livecode-subset", "modular_rsi", "opencode")
            or original["formal_data_used"] or original["runs_formal_eval"] or original["model"] != "deepseek-flash"
            or original["worker"]["type"] != "miniagent"
            or set(p.name for p in (run / "invocations").iterdir()) != {"source-000001", "source-000002", worker}
        ):
            raise ValueError("Expected the frozen LiveCode ModularRSI worker interruption")
        archive = _RecordedContrasts()
        await archive.recover(run, original)
        return cls(binding, recipe, image, upstream, archive=archive, worker=worker)

    def __init__(self, binding, recipe, image, upstream, *, archive, worker):
        super().__init__(binding, recipe, image, upstream, archived_source=archive)
        if archive.counts or set(self.pending) != {worker}:
            raise ValueError("Expected only the sealed analyzer after the LiveCode contrasts")
        self.archive = archive
        self.worker_reply = SealedWorkerReply.load(self.source, worker, "identical_json_repeat", self.original_error)

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def use_original(agent, task):
            if not self.archive.episodes:
                return await runtime(agent, task)
            snapshot, expected, trajectory = self.archive.episodes.popleft()
            if agent.snapshot.id != snapshot or task != expected:
                raise ValueError("LiveCode contrast task or snapshot changed")
            return trajectory

        return use_original

    def verify_history(self, directory):
        if self.archive.episodes:
            raise ValueError("Unconsumed LiveCode contrasts")
        super().verify_history(directory)
        write_json(directory / "continued-livecode-contrasts.json", {
            "source": str(self.source), "contrasts": self.archive.proofs,
        })
