"""Preserve native OfficeQA-Pro source evidence before repairing an RRSI digest."""

from collections import Counter, deque
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .officeqa import CorpusTools, OfficeQACorpusEnvironment
from .runtime.pi_replay import normalize_pi_request, replay_pi_reply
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


class OfficeQAPiLimitFirstCall:
    """Keep all settled corpus turns before giving Pi one final-answer request."""

    invocation = "source-000001"
    prior = None

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        status = _read(run / "status.json")
        original = run / "invocations" / self.invocation
        if (
            set(binding) != {"directory", "manifest_sha256", "officeqa_pi_turn_limit"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != ("officeqa_pro", "ahe", "pi")
            or old["model"] != "deepseek-flash" or old["formal_data_used"] is not False
            or old["runs_formal_eval"] is not False or old["upstream_commit"] != upstream or old["image"] != image
            or old.get("first_source_call") or old.get("resume_from") or old.get("invocation_prefix")
            or (run / "trust/selection.json").exists() or set(original.parent.iterdir()) != {original}
            or status.get("status") != "failed" or status.get("error") != "Native trajectory failed: Pi reached max_turns"
            or old["target"]["max_turns"] != 40 or recipe["target"] != {**old["target"], "max_turns": 48}
            or any(old.get(key) != value for key, value in recipe.items() if key not in ("first_source_call", "target"))
        ):
            raise ValueError("Expected the same first OfficeQA Pi rollout with a bounded turn allowance")
        self.inputs, process, result = (_read(original / name) for name in ("input.json", "process.json", "result.json"))
        replies = list(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
        output = result["document"]
        if (
            signature(self.inputs) != result["input_sha256"] or self.inputs["config"]["max_turns"] != 40
            or output["status"] != "error" or output["error_message"] != "Pi reached max_turns"
            or process["returncode"] or process["wire_errors"] or process["inference_calls"] != len(replies)
            or [row[0] for row in replies] != [f"{self.invocation}-{i:04d}" for i in range(1, 41)]
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in replies)
        ):
            raise ValueError("Original OfficeQA Pi turn limit did not preserve its complete tool prefix")
        ledger = ledger_status(run / "provider-chat")
        self.spent = settled_spend(run, len(replies))
        self.request_count = len(replies)
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.requests = deque(replies)
        self.replayed = []
        self.continued = False
        self.witness = {"source": str(run), "archived_invocation_sha256": digest(original / "result.json"),
                        "old_max_turns": 40, "new_max_turns": 48}

    @property
    def used(self):
        return not self.requests and self.continued

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, directory, payload, invoke):
        original_config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"], "max_turns": 40}
        if {**payload, "config": original_config} != self.inputs or payload["config"]["max_turns"] != 48:
            raise ValueError("OfficeQA Pi continuation changed its frozen original input")

        def replay(protocol, body, request_id=None):
            if not self.requests:
                if self.continued or protocol != "chat" or request_id != f"{self.invocation}-0041":
                    raise ValueError("Expected only the first unbilled OfficeQA Pi request")
                self.continued = True
                messages = [*body["messages"], {"role": "user", "content":
                            "The lookup window has ended. Use the retrieved evidence to give your best supported "
                            "answer in the required <FINAL_ANSWER> tags now."}]
                write_json(directory / "continued-officeqa-pi.json", {
                    **self.witness, "reused_requests": self.replayed, "first_unbilled_request": request_id,
                })
                return invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)
            ident, previous, reply, _, _, checksum = self.requests[0]
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if (protocol != "chat" or request_id != ident
                    or normalize_pi_request(actual) != normalize_pi_request(previous)):
                raise ValueError(f"OfficeQA Pi replay changed its request at {ident}")
            decoded = replay_pi_reply(reply, previous, actual)
            self.requests.popleft()
            self.replayed.append({"call_id": ident, "sha256": checksum})
            return decoded

        return replay
