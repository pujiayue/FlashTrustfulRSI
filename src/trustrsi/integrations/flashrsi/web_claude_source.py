"""Resume a sealed Claude Code WideSearch source run at its rejected tool turn."""

from collections import Counter, deque
from pathlib import Path
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.claude_source import ClaudeSourcePrefix
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL
from trustrsi.provider import write_json

from . import create_benchmark
from .library_source import read, require
from .web_claude_audit import WebClaudeAuditTail, _rejected_turn
from .web_research_receipts import bind_web_episode_replay, replay_judge, verify_web_episode


_CHAT = "https://api.deepseek.com/chat/completions"


class _WideSearchSourceTail(WebClaudeAuditTail):
    def guard_worker(self, provider, timeout):
        guarded = super().guard_worker(provider, timeout)

        def invoke(protocol, body, request_id=None):
            transport = provider if request_id in self.archived_workers else guarded
            return transport.invoke(protocol, body, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)


class WebClaudeSourcePrefix(ClaudeSourcePrefix):
    """Regrade sealed episodes and consume the original optimizer and actor replies."""

    async def prepare(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest_path = run / "manifest.json"
        old = read(manifest_path)
        (environment,) = old["environments"]
        require(
            set(binding) == {"directory", "manifest_sha256", "widesearch_claude_source_prefix"}
            and digest(manifest_path) == binding["manifest_sha256"]
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"]) == ("widesearch", "gepa", "claude_code")
            and old["scope"] == "development_only" and not old["formal_data_used"] and not old["runs_formal_eval"]
            and old["model"] == "deepseek-flash" and old["worker"]["type"] == "llm"
            and old["image"] == image and old["upstream_commit"] == upstream
            and not old.get("resume_from") and not old.get("invocation_prefix")
            and environment["name"] == "web-research-native"
            and read(run / "status.json")["status"] == "failed" and not (run / "trust/selection.json").exists()
            and all(old.get(key) == value for key, value in recipe.items() if key != "invocation_prefix"),
            "Expected an unchanged, sealed GEPA WideSearch source failure",
        )
        rejection, boundary = _rejected_turn(run)
        interrupted, ordinal = rejection["call_id"].rsplit("-", 1)
        *earlier, terminal = sorted((run / "invocations").iterdir())
        require(terminal.name == interrupted and [path.name for path in earlier] ==
                [f"source-{i:06d}" for i in range(1, len(earlier) + 1)],
                "Expected contiguous WideSearch source invocations")
        self.inputs, process, result = (read(terminal / name) for name in ("input.json", "process.json", "result.json"))
        require(not self.inputs["editing"] and not process["returncode"]
                and process["inference_calls"] == int(ordinal) and result["document"]["status"] == "error"
                and signature(self.inputs) == result["input_sha256"], "Rejected turn did not match the native source")
        actor = tuple(settled(run, "messages", MESSAGES_URL, witnessed_rejection=rejection["call_id"]))
        counts = Counter()
        prefix = []
        for identifier, *receipt in actor:
            episode, number = identifier.rsplit("-", 1)
            counts[episode] += 1
            require(number == f"{counts[episode]:04d}", "Noncontiguous official Messages turns")
            if episode == interrupted:
                prefix.append(("source-000001-" + number, *receipt))
        require(len(prefix) == int(ordinal) - 1 and set(counts) == {path.name for path in [*earlier, terminal]},
                "Unmatched official source calls")
        # The cached episodes do not enter the native container. Its first local invocation is the resumed one.
        self.tail = _WideSearchSourceTail(run, "source", self.inputs, prefix, boundary, rejection)
        self.tails = self.tail.tails
        self.used = False

        history = [(path, read(path)) for path in sorted((run / "trust/native/trajectories").glob("*.json"))]
        workers = tuple(settled(run, "chat", _CHAT))
        self.workers = {}
        for index, (entry, (identifier, request, reply, *_)) in enumerate(zip(
            (item for _, item in history if "prompt" in item and "trajectory" in item), workers, strict=True
        ), 1):
            require(identifier == f"text-worker-{index:08d}"
                    and request["messages"][-1]["content"] == entry["prompt"]
                    and reply["choices"][0]["message"]["content"] == entry["trajectory"]["output"],
                    "An optimizer reply differs from its native archive")
            self.workers[identifier] = (request, reply)
        self.tail.archived_workers = frozenset(self.workers)

        judges = tuple(settled(run, "judge", _CHAT))
        judge, unconsumed = replay_judge(judges, old["budget"]["per_call_output"])
        benchmark = create_benchmark(old["source"])
        tasks = {task.task_id: task for split, cases in benchmark.load().items()
                 if split in ("train", "dev") for task in cases}
        archives = [(path, item) for path, record in history for item in record.get("trajectories", ())]
        self.episodes, self.proof = deque(), []
        for index, (path, archive) in enumerate(zip(earlier, archives, strict=True), 1):
            episode, proof = await verify_web_episode(
                run, benchmark, tasks, judge, index, path, archive, counts[path.name], miniagent=False
            )
            self.episodes.append(episode)
            self.proof.append(proof)
        require(not unconsumed, "An earlier independent WideSearch judge reply was not consumed")

        ledgers = [ledger_status(run / f"provider-{name}") for name in ("messages", "judge", "chat")]
        self.usage = {"requests": len(actor) + len(judges) + len(workers) + 1,
                      "input_tokens": sum(item["accounted_input"] for item in ledgers),
                      "output_tokens": sum(item["accounted_output"] for item in ledgers)}
        require(self.usage["requests"] == sum(len(item["calls"]) for item in ledgers),
                "Unmatched paid WideSearch receipts")
        self.spent = settled_spend(run, self.usage["requests"])
        return self

    def bind(self, runtime):
        resume = self.tail.bind_environment(runtime)

        async def execute(agent, task):
            return await (runtime if self.tail.resumed else resume)(agent, task)

        return bind_web_episode_replay(self.episodes, execute)

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.workers, self.tail.archived_workers)

    def verify_history(self, directory):
        old_events = read(self.source / "trust/events.json")
        require(not self.episodes and not self.workers and not self.tail.operations
                and read(directory / "events.json")[:len(old_events)] == old_events,
                "The recovered source did not preserve every earlier native event")
        super().verify_history(directory)
        write_json(directory / "continued-web-source.json", {
            "source": str(self.source), "cached_episodes": self.proof,
            "archived_optimizer_replies": len(self.tail.archived_workers),
            "archived_public_observations": self.tail.observed, "replaced_request": self.tail.receipt,
        })
