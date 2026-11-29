"""Resume the failed editor of a sealed public research development run."""

from collections import Counter, deque
import json
from pathlib import Path
import re

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .web_research_receipts import bind_web_episode_replay, replay_judge, verify_web_episode


_ENDPOINT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


class ArchivedResearchSource:
    """Verify ordered source rollouts and their original independent judge calls."""

    def __init__(self, run, budget):
        self.run = run
        self.auxiliary = tuple(settled(run, "judge", _ENDPOINT))
        self.budget = budget
        self.ready = deque()
        self.confirmed = {}
        self.proofs = []

    async def prepare(self, source_spec, editor):
        judge, judge_calls = replay_judge(self.auxiliary, self.budget["per_call_output"])
        calls = Counter(name.rsplit("-", 1)[0] for name, *_ in settled(
            self.run, "chat", _ENDPOINT, witnessed_rejection=editor,
        ) if name.startswith("source-"))
        bench = create_benchmark(source_spec)
        tasks = {task.task_id: task for split, rows in bench.load().items()
                 if split in ("train", "dev") for task in rows}
        archives = [(trace, row) for trace in sorted((self.run / "trust/native/trajectories").glob("*.json"))
                    for row in _read(trace).get("trajectories", ())]
        invocations = sorted((self.run / "invocations").glob("source-*"))
        for index, (invocation, archive) in enumerate(zip(invocations, archives, strict=True), 1):
            count = calls.pop(invocation.name)
            result, proof = await verify_web_episode(
                self.run, bench, tasks, judge, index, invocation, archive, count, miniagent=True)
            self.ready.append(result)
            self.confirmed[invocation.name] = count
            self.proofs.append(proof)
        if calls or judge_calls or not self.ready:
            raise ValueError("Unmatched original research source or judge receipts")

    def confirm_paid_invocation(self, invocation, process, count):
        if self.confirmed.pop(invocation.name) != count:
            raise ValueError("Original research source request count changed")


class ResearchEditorPrefix(InvocationPrefix):
    """Use the same native evolution after a witnessed editor output truncation."""

    @classmethod
    async def prepare(cls, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        old = _read(run / "manifest.json")
        editor = binding.get("editor_rejection", "")
        marker = {"ahe": "[AHE: evolve]", "modular_rsi": "[ModularRSI: edit]"}.get(old["algorithm"]["name"])
        if (set(binding) != {"directory", "manifest_sha256", "research_editor_prefix", "editor_rejection"}
                or (old["source"]["name"], old["harness"]) != ("deepsearchqa", "miniagent")
                or not marker or not re.fullmatch(r"worker-[0-9]{6}", editor)
                or not _read(run / "invocations" / editor / "input.json")["prompt"].startswith(marker)):
            raise ValueError("Expected a sealed DeepSearchQA editor interruption")
        rejected, = (call for call in ledger_status(run / "provider-chat")["calls"] if call["state"] != "success")
        if rejected["state"] != "invalid_response" or rejected["call_id"].rsplit("-", 1)[0] != editor:
            raise ValueError("Expected one local rejection on the named editor")
        archive = ArchivedResearchSource(run, old["budget"])
        await archive.prepare(old["source"], rejected["call_id"])
        return cls(binding, recipe, image, upstream, archived_source=archive)

    def __init__(self, binding, recipe, image, upstream, *, archived_source):
        super().__init__(binding, recipe, image, upstream, archived_source=archived_source)
        self.archived = archived_source
        self.editor = self.tails[binding["editor_rejection"]]
        if self.archived.confirmed or not self.editor.truncated:
            raise ValueError("The original editor interruption or source archive did not match")

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return bind_web_episode_replay(self.archived.ready, runtime)

    def verify_history(self, directory):
        if self.archived.ready:
            raise ValueError("An original research source trajectory was not consumed")
        super().verify_history(directory)
        write_json(directory / "continued-web-editor.json", {
            "source": str(self.source), "source_episodes": self.archived.proofs,
            "editor": self.editor.receipt, "model_calls_in_replay": 0,
        })
