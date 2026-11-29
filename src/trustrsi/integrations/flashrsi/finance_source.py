"""Resume a strict EvoPath policy submission from earlier native source evidence."""

from collections import defaultdict, deque
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.benchmarks.evopath_finance import POLICIES
from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.editor_tail import extend_prefix
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.evidence.worker_reply import SealedWorkerReply
from trustrsi.integrations.finance import FinancePolicyEnvironment
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json


_CHAT = "https://api.deepseek.com/chat/completions"
_INSTRUCTION = "Return a single allowed policy name and stop immediately. Do not append a note or explanation."


def _read(path):
    return json.loads(path.read_bytes())


class FinanceSubmissionPrefix:
    """Replay original native grades and optimizer replies before the missing submission."""

    replay_worker_invocations = False

    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        original = _read(manifest)
        state = _read(run / "status.json")
        if (set(binding) != {"directory", "manifest_sha256", "finance_submission_prefix"}
                or digest(manifest) != binding["manifest_sha256"]
                or (original["source"]["name"], original["algorithm"]["name"], original["harness"])
                != ("evopath-finance-subset", "evoprompt", "miniagent")
                or original["worker"]["type"] != "llm" or original["image"] != image
                or original["upstream_commit"] != upstream or original["model"] != "deepseek-flash"
                or original["runs_formal_eval"] or original.get("invocation_prefix") or original.get("resume_from")
                or (run / "trust/selection.json").exists() or state["status"] != "failed"
                or state["error"] != "Native agent did not return one valid bounded finance policy"
                or any(original.get(k) != v for k, v in recipe.items() if k not in ("job_id", "invocation_prefix"))):
            raise ValueError("Expected a sealed native finance policy-format rejection")
        benchmark = create_benchmark(original["source"])
        tasks = {task.task_id: task for role, rows in benchmark.load().items()
                 if role in ("train", "dev") for task in rows}
        groups = defaultdict(list)
        self.worker = {}
        for name, request, reply, _, _, checksum in settled(run, "chat", _CHAT):
            if name.startswith("text-worker-"):
                self.worker[name] = (request, reply)
            else:
                groups[name.rsplit("-", 1)[0]].append((name, request, reply, checksum))
        self.worker_count = len(self.worker)
        self.worker_ids = frozenset(self.worker)
        invocations = sorted((run / "invocations").iterdir())
        traces = [(path, row) for path in sorted((run / "trust/native/trajectories").glob("*.json"))
                  for row in _read(path).get("trajectories", ())]
        stopped = invocations.pop()
        self.ready, self.proofs = deque(), []
        for invocation, (trace, row) in zip(invocations, traces, strict=True):
            task = tasks[row["task"]["task_id"]]
            inputs, record, files = self._submission(invocation, groups.pop(invocation.name))
            leading, *messages = row["messages"]
            policy, simulator = messages[-2:]
            if (not inputs["prompt"].startswith(task.question + "\n") or row["status"] != "finished"
                    or leading["snapshot_id"] != inputs["snapshot_id"] or messages[:-2] != record["messages"]
                    or policy["type"] != "FinancePolicySelection" or policy["raw_output"] != record["answer"]
                    or policy["policy"] != row["output"] or row["task"] != native_adapter.records.task_record(task)):
                raise ValueError("Archived finance execution differs from the native submission")
            replay = native_adapter.records.decode(
                {**{k: v for k, v in row.items() if k != "task"}, "messages": messages}, task=task)
            graded, = benchmark.grade((replay,))
            if graded.metrics != row["metrics"] or dict(graded.messages[-1]) != simulator:
                raise ValueError("Independent finance simulator grade did not reproduce")
            self.proofs.append({"task_id": task.task_id, "scores": dict(graded.metrics),
                                "witnesses": {str(p.relative_to(run)): digest(p) for p in (*files, trace)}})
            self.ready.append((inputs["snapshot_id"], task, graded))
        entries = groups.pop(stopped.name)
        ident, self.request, response, checksum = entries[0]
        inputs, native, files = self._submission(stopped, entries)
        if (groups or not self.ready or len(entries) != 1
                or native["answer"].strip().splitlines()[-1].strip().casefold() in POLICIES
                or response["choices"][0]["message"]["content"] != native["answer"]):
            raise ValueError("Expected only the final rejected finance submission")
        self.stopped_snapshot = inputs["snapshot_id"]
        self.stopped_task, = [task for task in tasks.values() if inputs["prompt"].startswith(task.question + "\n")]
        self.failure = {"call_id": ident, "request_sha256": checksum,
                        "witnesses": {str(p.relative_to(run)): digest(p) for p in files}}
        ledger = ledger_status(run / "provider-chat")
        self.usage = {"requests": len(ledger["calls"]), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(run, self.usage["requests"])
        self.retrying = self.retried = False

    @staticmethod
    def _submission(invocation, entries):
        files = tuple(invocation / n for n in ("input.json", "process.json", "result.json"))
        inputs, process, result = map(_read, files)
        native = result["document"]["native_result"]
        if (signature(inputs) != result["input_sha256"] or inputs["editing"] or process["returncode"]
                or process.get("wire_errors") or process["inference_calls"] != len(entries)
                or [row[0] for row in entries] != [f"{invocation.name}-{i:04d}" for i in range(1, len(entries) + 1)]
                or native["stop_reason"] != "completed"):
            raise ValueError("Native finance invocation does not match its settled requests")
        return inputs, native, files

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        worker = text_worker_transport(provider, self.worker, self.worker_ids)

        def invoke(protocol, body, request_id=None):
            if not self.retrying:
                return worker.invoke(protocol, body, request_id=request_id)
            request = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.retried or self.worker or request != self.request or protocol != "chat":
                raise ValueError("The retried finance submission differs from the original model request")
            self.retried = True
            messages = [*body["messages"], {"role": "user", "content": _INSTRUCTION}]
            return provider.invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    def bind(self, runtime):
        async def run(agent, task):
            if self.ready:
                snapshot, expected, observed = self.ready.popleft()
                if snapshot != agent.snapshot.id or task != expected:
                    raise ValueError("Native finance source order or snapshot changed")
                return observed
            if self.retried:
                return await runtime(agent, task)
            if task != self.stopped_task or agent.snapshot.id != self.stopped_snapshot:
                raise ValueError("Expected the original rejected finance task and snapshot")
            self.retrying = True
            try:
                return await runtime(agent, task)
            finally:
                self.retrying = False

        return run

    def verify_history(self, trust):
        original = _read(self.source / "trust/events.json")
        if self.ready or self.worker or not self.retried or _read(trust / "events.json")[:len(original)] != original:
            raise ValueError("Native finance continuation changed previously verified history")
        write_json(trust / "continued-finance-submission.json", {
            "source": str(self.source), "source_episodes": self.proofs,
            "reused_worker_replies": self.worker_count, "interrupted_submission": self.failure,
            "format_instruction": _INSTRUCTION,
        })


class RecordedFinanceEpisodes:
    """Independently regrade the completed finance episodes before continuing an editor."""

    auxiliary = ()

    def __init__(self, run, manifest, rejected, baseline_names, *, responses=False):
        self.episodes = deque()
        self.counts = {}
        self.proofs = []
        self.benchmark = create_benchmark(manifest["source"])
        self.tasks = tuple(task for role, rows in self.benchmark.load().items()
                           if role in ("train", "dev") for task in rows)
        self.responses = responses
        if responses:
            from .runtime.responses import DeepSeekResponsesProvider, validate_response

            requests = list(settled(run, "responses", DeepSeekResponsesProvider.endpoint))
            for _, _, response, *_ in requests:
                validate_response(response)
        else:
            requests = list(settled(run, "chat", _CHAT, witnessed_rejection=rejected))
        for index, baseline_name in enumerate(baseline_names, 1):
            name = f"source-{index:06d}"
            if baseline_name.endswith("-gate.json"):
                self._reproduce_rejected_gate(run, requests, name, baseline_name)
            else:
                self._recover(run, requests, name, baseline_name)

    def _reproduce_rejected_gate(self, run, requests, invocation, filename):
        path = run / "trust/native/trajectories" / filename
        gate = _read(path)
        folder = run / "invocations" / invocation
        files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
        inputs, process, result = map(_read, files)
        outcome = result["document"]
        replies = [row for row in requests if row[0].startswith(invocation + "-")]
        prompt = inputs.get("original_prompt", inputs["prompt"])
        task, = (item for item in self.tasks if prompt.startswith(item.question + "\n"))
        content = self._answer_text(replies[-1][2]) if replies else None
        if (
            signature(inputs) != result["input_sha256"] or process["returncode"] or process["wire_errors"]
            or process["inference_calls"] != len(replies) or gate["snapshot_id"] != inputs["snapshot_id"]
            or [row[0] for row in replies] != [f"{invocation}-{i:04d}" for i in range(1, len(replies) + 1)]
            or outcome["status"] != "finished" or gate["passed"] is not False
            or not isinstance(content, str) or not content.strip()
            or not outcome["output"].strip().endswith(content.strip())
        ):
            raise ValueError("The native policy rejection does not match its real execution")
        trajectory = native_adapter.records.decode({k: v for k, v in outcome.items() if k != "task"}, task=task)
        try:
            FinancePolicyEnvironment.select_policy(trajectory, task, POLICIES)
        except ValueError as error:
            if str(error) != gate["problem"]:
                raise ValueError("The original finance gate rejection did not reproduce") from error
            self.episodes.append((inputs["snapshot_id"], task, error))
        else:
            raise ValueError("The original finance gate unexpectedly accepted the replayed policy")
        self.counts[invocation] = len(replies)
        self.proofs.append({"task_id": task.task_id, "native_gate_rejection": gate,
                            "witnesses": {str(p.relative_to(run)): digest(p) for p in (*files, path)}})

    def _recover(self, run, requests, invocation, baseline_name):
        baseline = run / "trust/native/trajectories" / baseline_name
        row, = _read(baseline)["trajectories"]
        folder = run / "invocations" / invocation
        files = tuple(folder / name for name in ("input.json", "process.json", "result.json"))
        inputs, process, result = map(_read, files)
        native = result["document"]
        if "native_result" in native:
            if inputs["editing"] or native["edited_files"] is not None:
                raise ValueError("The original MiniAgent finance source must be a read-only run")
            document = native["native_result"]
            native = {"status": "finished" if document["stop_reason"] == "completed" else "error",
                      "messages": document["messages"], "output": document["answer"]}
        replies = [receipt for receipt in requests if receipt[0].startswith(invocation + "-")]
        task, = (task for task in self.tasks if task.task_id == row["task"]["task_id"])
        snapshot, *messages = row["messages"]
        selection, simulator = messages[-2:]
        policy = selection["policy"]
        content = self._answer_text(replies[-1][2]) if replies else None
        if (
            not replies or process["inference_calls"] != len(replies) or process["returncode"]
            or process.get("wire_errors") or signature(inputs) != result["input_sha256"]
            or [r[0] for r in replies] != [f"{invocation}-{i:04d}" for i in range(1, len(replies) + 1)]
            or native["status"] != row["status"] or row["status"] != "finished"
            or snapshot["snapshot_id"] != inputs["snapshot_id"] or messages[:-2] != native["messages"]
            or not inputs.get("original_prompt", inputs["prompt"]).startswith(task.question + "\n")
            or row["task"] != native_adapter.records.task_record(task)
            or selection["type"] != "FinancePolicySelection" or selection["task_id"] != task.task_id
            or selection["raw_output"] != native["output"] or policy != row["output"]
            or policy not in POLICIES
            or not isinstance(content, str) or not content.strip()
            or not native["output"].strip().endswith(content.strip())
        ):
            raise ValueError("Sealed finance baseline differs from its native task or transcript")
        result = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
        graded, = self.benchmark.grade((result,))
        if graded.metrics != row["metrics"] or dict(graded.messages[-1]) != simulator:
            raise ValueError("Independent finance baseline simulation did not reproduce")
        self.episodes.append((inputs["snapshot_id"], task, graded))
        self.counts[invocation] = len(replies)
        self.proofs.append({"task_id": task.task_id, "scores": dict(graded.metrics),
                            "witnesses": {str(f.relative_to(run)): digest(f) for f in (*files, baseline)}})

    def _answer_text(self, response):
        if not self.responses:
            choice, = response["choices"]
            return choice["message"].get("content") if choice.get("finish_reason") == "stop" else None
        return "\n".join(part["text"] for item in response["output"]
                         if item.get("role") == "assistant" and item.get("phase") == "final_answer"
                         for part in item["content"] if part["type"] == "output_text")

    def confirm_paid_invocation(self, invocation, process, count):
        if self.counts.pop(invocation.name, None) != count:
            raise ValueError("Unexpected historical finance source request count")

    def extend(self, run, recipe, calls, extension):
        terminal = extension["terminal_editor"]
        folder = run / "invocations"
        path = folder / terminal
        states = calls.get(terminal)
        required = {"directory", "manifest_sha256", "terminal_editor", "editor_result_sha256"}
        if terminal != max(p.name for p in folder.glob("worker-*")) or (
            extension["editor_result_sha256"] != digest(path / "result.json")
        ):
            raise ValueError("Unexpected terminal ModularRSI finance worker")
        if extension.get("normalize_duplicate_reply") is True:
            state = _read(run / "status.json")
            if (set(extension) != required | {"normalize_duplicate_reply"}
                    or terminal != "worker-000008" or states != ["success"] * 3
                    or state["error_type"] != "JSONDecodeError"):
                raise ValueError("Expected the witnessed second finance analyzer repetition")
            SealedWorkerReply.load(run, terminal, "identical_json_repeat", state["error"])
            refusal = None
        else:
            reopened = extension.get("restore_bounded_file_write") is True
            mode = ({"preceding", "restore_bounded_file_write", "continued_turn_sha256"} if reopened
                    else {"withhold_full_file_write"})
            turns = 5 if reopened else 10
            if (
                set(extension) != required | mode or terminal != "worker-000010"
                or not _read(path / "input.json")["prompt"].startswith("[ModularRSI: integrate]")
                or (not reopened and extension["withhold_full_file_write"] is not True)
                or states != ["success"] * turns + ["invalid_response"]
            ):
                raise ValueError("Expected the sealed ModularRSI finance integration interruption")
            refusal = f"{terminal}-{turns + 1:04d}"
        trajectories = [p for p in sorted((run / "trust/native/trajectories").glob("*.json"))
                        if _read(p).get("trajectories")]
        previous = len(self.proofs)
        if any(digest(file) != proof["witnesses"].get(str(file.relative_to(run)))
               for file, proof in zip(trajectories[:previous], self.proofs, strict=True)):
            raise ValueError("Intermediate finance run did not retain its original source episodes")
        requests = list(settled(run, "chat", _CHAT, witnessed_rejection=refusal))
        for inv, file in zip(sorted(folder.glob("source-*")), trajectories[previous:], strict=True):
            self._recover(run, requests, inv.name, file.name)
            if calls.pop(inv.name, None) != ["success"] * self.counts.pop(inv.name):
                raise ValueError("Intermediate finance episode lacks settled provider evidence")
        return ()


class _FinanceEpisodePrefix(InvocationPrefix):
    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if not self.archived.episodes:
                return await runtime(agent, task)
            snapshot, expected, observed = self.archived.episodes.popleft()
            if agent.snapshot.id != snapshot or task != expected:
                raise ValueError("Native finance source order or snapshot changed")
            if isinstance(observed, ValueError):
                raise observed
            return observed

        return run

    def record_history(self, directory, filename, **witness):
        if self.archived.episodes:
            raise ValueError("Original finance episodes were not consumed")
        super().verify_history(directory)
        proofs = self.archived.proofs
        source = {"source_episode": proofs[0]} if len(proofs) == 1 else {"source_episodes": proofs}
        write_json(directory / filename, {"source": str(self.source), **source, **witness})


class FinanceEditorPrefix(_FinanceEpisodePrefix):
    """Keep the verified baseline and worker replies, then finish a truncated editor."""

    target_editors = {
        ("ahe", "hermes"): ("worker-000003", "[AHE: evolve]", ("00001-baseline.json",)),
        ("adas", "pi"): ("worker-000001", "[ADAS: propose]", ("00001-seed.json",)),
        ("modular_rsi", "miniagent"): ("worker-000002", "[ModularRSI: edit]",
                                      ("00001-contrast.json", "00002-contrast.json")),
    }

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = _read(run / "manifest.json")
        name = binding["editor_rejection"]
        extension = binding.get("extension")
        original_binding = {key: value for key, value in binding.items() if key != "extension"}
        target = self.target_editors.get((manifest["algorithm"]["name"], manifest["harness"]))
        if (set(original_binding) != {"directory", "manifest_sha256", "finance_editor_prefix", "editor_rejection"}
                or manifest["source"]["name"] != "evopath-finance-subset" or target is None or name != target[0]
                or (extension is not None and manifest["algorithm"]["name"] != "modular_rsi")
                or not _read(run / "invocations" / name / "input.json")["prompt"].startswith(target[1])):
            raise ValueError("Expected a witnessed finance editor interruption")
        failed, = [row for row in ledger_status(run / "provider-chat")["calls"] if row["state"] != "success"]
        if failed["state"] != "invalid_response" or failed["call_id"].rsplit("-", 1)[0] != name:
            raise ValueError("The original finance editor must have one terminal provider rejection")
        self.archived = RecordedFinanceEpisodes(run, manifest, failed["call_id"], target[2])
        super().__init__(original_binding, recipe, image, upstream, archived_source=self.archived)
        tail, = self.tails.values()
        if not tail.truncated or self.archived.counts:
            raise ValueError("Expected a truncated editor after the verified finance baseline")
        if manifest["algorithm"]["name"] == "adas":
            if tail.remaining != 2 or set(tail.edits) != {"runtime/pi_native/compaction.py"}:
                raise ValueError("Expected the witnessed ADAS compaction edit and two remaining turns")
            tail.withhold_full_file_writes()
        elif manifest["algorithm"]["name"] == "modular_rsi":
            if tail.remaining != 12 or tail.edits:
                raise ValueError("Expected the original untouched ModularRSI editor")
            tail.withhold_full_file_writes()
        else:
            self._restore_final_only_tools(run, name, failed["call_id"], tail)
        if extension is not None:
            extend_prefix(self, extension, recipe, archived_source=self.archived)
        self.editor = next(iter(self.tails.values())).receipt

    @staticmethod
    def _restore_final_only_tools(run, name, rejected, tail):
        if tail.remaining != 1 or tail.edits:
            raise ValueError("Expected an unused finance checkout with one original editor turn left")
        tools = tail.first.get("tools")
        if tail.native_tools or not tools or any(
            request.get("tools") != tools
            for ident, request, *_ in settled(run, "chat", _CHAT, witnessed_rejection=rejected)
            if ident.startswith(name + "-")
        ):
            raise ValueError("Expected stable editor tools followed by a final-only truncated request")
        tail.native_tools = tools
        tail.remaining += 4
        tail.receipt["extension_after_truncation"] = {"previous_remaining_turns": 1, "additional_turns": 4}

    def verify_history(self, directory):
        self.record_history(directory, "continued-finance-editor.json", editor=self.editor)


class FinanceWorkerReplyPrefix(_FinanceEpisodePrefix):
    """Keep the original contrasts and normalize a repeated analyzer JSON reply."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        path = run / "manifest.json"
        original = _read(path)
        extension = binding.get("extension")
        original_binding = {key: value for key, value in binding.items() if key != "extension"}
        harness = original["harness"]
        worker, sources = {"openclaw": ("worker-000001", 2), "opencode": ("worker-000009", 11)}.get(harness, ("", 0))
        invocations = run / "invocations"
        if (
            set(original_binding) != {"directory", "manifest_sha256", "finance_duplicate_json_worker"}
            or digest(path) != binding["manifest_sha256"]
            or (original["source"]["name"], original["algorithm"]["name"]) != ("evopath-finance-subset", "modular_rsi")
            or original["scope"] != "development_only" or original["formal_data_used"]
            or original["worker"]["type"] != "miniagent" or not worker
            or len(list(invocations.glob("source-*"))) != sources
            or max(p.name for p in invocations.glob("worker-*")) != worker
            or (extension is not None and harness != "openclaw")
        ):
            raise ValueError("Expected the witnessed duplicate JSON finance analyzer failure")
        trajectories = run / "trust/native/trajectories"
        source_files = [p.name for p in sorted(trajectories.glob("*-contrast.json"))]
        if harness == "opencode":
            source_files.insert(2, "00008-gate.json")
        if len(source_files) != sources:
            raise ValueError("Incomplete source evidence before the archived analyzer")
        self.archived = RecordedFinanceEpisodes(run, original, None, source_files)
        super().__init__(original_binding, recipe, image, upstream, archived_source=self.archived)
        if self.archived.counts or set(self.pending) != {f"worker-{i:06d}" for i in range(1, int(worker[7:]) + 1)}:
            raise ValueError("Expected only the sealed finance analyzer after source regrading")
        self.worker_reply = SealedWorkerReply.load(self.source, worker, "identical_json_repeat", self.original_error)
        self.normalize_duplicate_reply = extension is not None
        if extension is not None:
            previous = _read(Path(extension["directory"]) / "manifest.json")
            usage = {**self.usage, "accounted_units": self.spent}
            if extension.get("normalize_duplicate_reply") is not True or previous["replayed_usage"] != usage:
                raise ValueError("Expected a second duplicate reply after the verified source and worker replay")
            extend_prefix(self, extension, recipe, archived_source=self.archived)

    def verify_history(self, directory):
        self.record_history(directory, "continued-finance-worker.json",
                            worker_normalization=self.worker_reply.rule)


class _IncompleteFinanceAnalysis:
    """Ask for a complete analysis only at the worker whose official answer was incomplete."""

    def __init__(self, run, worker, error):
        folder = run / "invocations" / worker
        inputs = _read(folder / "input.json")
        document = _read(folder / "result.json")["document"]
        receipt, = [r for r in settled(run, "chat", _CHAT) if r[0].startswith(worker + "-")]
        name, self.request, response, _, _, checksum = receipt
        choice, = response["choices"]
        answer = choice["message"]["content"]
        if (
            not inputs["prompt"].startswith("[ModularRSI: analyze]") or inputs["editing"]
            or document["edited_files"] is not None or document["native_result"]["stop_reason"] != "completed"
            or choice["message"].get("tool_calls") or choice["finish_reason"] != "stop"
            or answer != "I" or document["native_result"]["answer"] != answer
            or error != "Expecting value: line 1 column 1 (char 0)"
        ):
            raise ValueError("Expected the witnessed one-character finance analysis reply")
        self.remaining = inputs["config"]["max_turns"]
        self.aliases = {}
        self.dispatched = False
        self.witness = {"original_call": name, "original_request_sha256": checksum,
                        "original_result_sha256": digest(folder / "result.json")}

    def bind(self, invoke, out):
        def submit(protocol, body, request_id=None):
            original = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.dispatched or protocol != "chat" or original != self.request:
                raise ValueError("The resumed finance worker request differs from its sealed input")
            self.dispatched = True
            messages = [*body["messages"], {"role": "user", "content":
                        "Return one complete JSON array using the requested findings schema. "
                        "Use [] when there are no findings. Return the array alone without prose, fences or tools."}]
            write_json(out / "continued-finance-analysis.json", self.witness)
            return invoke(protocol, {**body, "messages": messages, "tool_choice": "none"}, request_id=request_id)

        return submit

    def verify_export(self, document):
        native = document["native_result"]
        if (
            not self.dispatched or native["stop_reason"] != "completed" or document["edited_files"] is not None
            or type(json.loads(native["answer"].strip())) is not list
        ):
            raise ValueError("The resumed finance worker did not produce a valid analysis array")


class FinanceAnalysisPrefix(_FinanceEpisodePrefix):
    """Replay completed Codex source simulations before completing one invalid analyzer reply."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        worker = "worker-000003"
        if (
            set(binding) != {"directory", "manifest_sha256", "finance_incomplete_json_worker"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != ("evopath-finance-subset", "modular_rsi", "codex")
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["worker"]["type"] != "miniagent"
        ):
            raise ValueError("Expected the original Codex finance analyzer parse rejection")
        source_files = [p.name for p in sorted((run / "trust/native/trajectories").glob("*-contrast.json"))]
        if len(source_files) != 6:
            raise ValueError("Expected every completed native finance contrast before the analyzer")
        self.archived = RecordedFinanceEpisodes(run, old, None, source_files, responses=True)
        super().__init__(binding, recipe, image, upstream, archived_source=self.archived)
        if self.archived.counts or self.pending.keys() != {f"worker-{i:06d}" for i in range(1, 4)}:
            raise ValueError("Incomplete native finance worker chain")
        self.tails[worker] = _IncompleteFinanceAnalysis(run, worker, self.original_error)

    def verify_history(self, directory):
        tail, = self.tails.values()
        if not tail.dispatched:
            raise ValueError("The sealed analyzer request was not continued")
        self.record_history(directory, "continued-finance-worker.json", analyzer=tail.witness)
