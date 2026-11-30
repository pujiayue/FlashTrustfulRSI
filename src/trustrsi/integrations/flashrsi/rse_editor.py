"""Continue a bounded workbook editor using independently regraded source episodes."""

from collections import deque
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.evidence.editor_tail import extend_prefix
from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .rse_receipts import _read, verified_rse_rollout
from .rse_workbooks import RSEWorkbookEnvironment


class _RSESourceArchive:
    auxiliary = ()

    def __init__(self, run, manifest, count, *, rejected=None, labels=("contrast",), response_protocol="chat"):
        self.benchmark = create_benchmark(manifest["source"])
        config, = manifest["environments"]
        self.scorer = RSEWorkbookEnvironment(SimpleNamespace(
            config=config, directory=run, native_benchmarks=(self.benchmark,),
        ))
        splits = self.benchmark.load()
        self.tasks = (*splits["train"], *splits["dev"])
        self.scorer.prepare(self.tasks)
        self.pending = deque()
        self.counts = {}
        self.proof = []
        self.budget_boundary = None
        self.labels = labels
        self.response_protocol = response_protocol
        self.requests = self._append(run, count, rejected)

    def _append(self, run, count, rejected):
        directory = run / "trust/native/trajectories"
        traces = sorted(path for label in self.labels for path in directory.glob(f"*-{label}.json"))
        episodes = []
        for trace in traces:
            document = _read(trace)
            episodes.extend((trace, document["snapshot_id"], row["task"]["task_id"])
                            for row in document["trajectories"])
        episodes = episodes[len(self.proof):]
        invocations = sorted((run / "invocations").glob("source-*"))
        endpoint = ("https://api.deepseek.com/v1/responses" if self.response_protocol == "responses"
                    else "https://api.deepseek.com/chat/completions")
        requests = tuple(settled(run, self.response_protocol, endpoint, witnessed_rejection=rejected))
        if len(episodes) != count or len(invocations) != count:
            raise ValueError("Missing sealed workbook source episodes")
        for (trace, snapshot, task_id), invocation in zip(episodes, invocations, strict=True):
            row, _, event, calls = verified_rse_rollout(
                run, trace, invocation.name, self.benchmark, self.scorer, self.tasks, snapshot, requests, task_id=task_id,
                response_protocol=self.response_protocol,
            )
            self.pending.append((snapshot, row))
            self.counts[invocation.name] = len(calls)
            self.proof.append({"trajectory": str(trace), "sha256": digest(trace),
                               "workbook_sha256": event["workbook_sha256"], "task_id": row.task.task_id,
                               "official_replies": len(calls), "scores": dict(row.metrics)})
        return requests

    def extend(self, run, recipe, calls, extension):
        """Verify the source episodes before continuing with the next interrupted editor."""
        if extension.get("unbilled_source_ceiling") is True:
            from .rse_budget import WorkbookBudgetBoundary

            if len(self.proof) != 6 or self.budget_boundary is not None:
                raise ValueError("The workbook budget stop must follow the sealed editor chain")
            self.budget_boundary = WorkbookBudgetBoundary(run, self.benchmark, self.scorer, self.tasks, calls)
            self.pending.extend(self.budget_boundary.episodes)
            self.proof.extend(self.budget_boundary.receipts)
            return ()
        if len(self.proof) == 8 and extension["terminal_editor"] == "worker-000008":
            if any(name.startswith("source-") for name in calls):
                raise ValueError("The intermediate finding retry unexpectedly ran a source task")
            return ()
        if len(self.proof) == 14 and extension.get("keep_narrowed_tools") is True:
            if any(name.startswith("source-") for name in calls):
                raise ValueError("The editor retry unexpectedly repeated a workbook source task")
            return ()
        editor = "worker-000005"
        terminal = extension.get("terminal_editor")
        bounded_edit = extension.get("withhold_full_file_write") is True
        if len(self.proof) == 4 and bounded_edit and terminal == "worker-000007":
            self._append(run, 2, f"{terminal}-0019")
        elif len(self.proof) == 2 and terminal == "worker-000004" and extension.get("normalize_prefaced_analysis") is True:
            self._append(run, 2, None)
        elif len(self.proof) == 2 and terminal == editor and bounded_edit:
            self._append(run, 4, f"{editor}-0012")
        else:
            raise ValueError("Expected the sealed workbook continuation")
        for invocation, count in self.counts.items():
            if calls.pop(invocation, None) != ["success"] * count:
                raise ValueError("Intermediate workbook rollout requests do not match its evidence")
        self.counts.clear()
        return ()

    def confirm_paid_invocation(self, folder, process, count):
        if count != self.counts.pop(folder.name, None):
            raise ValueError("Workbook contrast is missing settled provider requests")

    def bind(self, runtime):
        async def run(agent, task):
            if not self.pending:
                return await runtime(agent, task)
            snapshot, row = self.pending.popleft()
            if task != row.task or agent.snapshot.id != snapshot:
                raise ValueError("Workbook contrast changed its task or snapshot")
            return row

        return run


class _MissingFindingField:
    """Re-ask a rejected ModularRSI analysis without reissuing its source tasks."""

    remaining = 0

    def __init__(self, run, invocation, requests):
        path = run / "invocations" / invocation
        original = _read(path / "input.json")
        native = _read(path / "result.json")["document"]["native_result"]
        (call, request, response, _, _, checksum), = [
            item for item in requests if item[0].startswith(invocation + "-")
        ]
        choice, = response["choices"]
        answer = choice["message"]["content"]
        (finding,) = json.loads(answer)
        prompt_fields = dict(line.split(": ", 1) for line in original["prompt"].splitlines()[1:4])
        targets = json.loads(prompt_fields["Editable module files"])
        tasks = {entry["task_id"] for entry in json.loads(prompt_fields["Contrastive task evidence"])}
        if (
            original["editing"] or not original["prompt"].startswith("[ModularRSI: analyze]")
            or native["stop_reason"] != "completed" or native["answer"] != answer
            or choice["finish_reason"] != "stop" or choice["message"].get("tool_calls")
            or set(finding) != {"target", "task_ids", "rationale"}
            or finding["target"] not in targets or not set(finding["task_ids"]) <= tasks
            or not finding["task_ids"] or not finding["rationale"].strip()
            or call != invocation + "-0001"
        ):
            raise ValueError("Expected a sealed analysis missing only its change field")
        self.messages = request["messages"]
        self.answer = answer
        self.proof = {"rejected_request": call, "request_sha256": checksum,
                      "source_result_sha256": digest(path / "result.json"), "missing_field": "change"}

    def messages_for_retry(self):
        feedback = (
            "Your previous finding omitted the required change field. Return one JSON array. "
            "Each finding must have exactly target, task_ids, rationale, and change. "
            "Describe an actionable change specific to the supplied evidence. Return [] if "
            "the evidence does not support a justified change."
        )
        return [*self.messages, {"role": "assistant", "content": self.answer}, {"role": "user", "content": feedback}]

    def bind(self, invoke, output):
        def retry(protocol, body, request_id=None):
            messages = body["messages"]
            if (protocol != "chat" or body.get("tools") or body.get("tool_choice") != "none"
                    or messages[:-1] != self.messages or messages[-1]["role"] != "user"):
                raise ValueError("The analysis retry changed the original evidence")
            write_json(output / "continued-rse-finding.json", self.proof)
            return invoke(protocol, {**body, "messages": self.messages_for_retry()}, request_id=request_id)
        return retry

    def verify_settled_completion(self, path, extension):
        rejected = extension["terminal_editor"] + "-0015"
        rows = settled(path.parents[1], "chat", "https://api.deepseek.com/chat/completions",
                       witnessed_rejection=rejected)
        (call, request, reply, *_), = [row for row in rows if row[0].startswith(path.name + "-")]
        process = _read(path / "process.json")
        native = _read(path / "result.json")["document"]["native_result"]
        choice, = reply["choices"]
        if (
            call != path.name + "-0001" or process["returncode"] or process["inference_calls"] != 1
            or _read(path / "continued-rse-finding.json") != self.proof
            or request["messages"] != self.messages_for_retry() or request.get("tools")
            or native["stop_reason"] != "completed" or choice["finish_reason"] != "stop"
            or choice["message"]["content"] != native["answer"]
        ):
            raise ValueError("The revised workbook finding does not match its archived response")


class _RSEWorkbookArchivedPrefix(InvocationPrefix):
    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def _record_history(self, directory, filename, **details):
        if self.archive.pending:
            raise ValueError("Not all recorded workbook trajectories were consumed")
        if boundary := self.archive.budget_boundary:
            boundary.verify()
        super().verify_history(directory)
        write_json(directory / filename, {
            "original": str(self.source), "source_episodes": self.archive.proof, **details,
        })


class RSEWorkbookEditorPrefix(_RSEWorkbookArchivedPrefix):
    """Preserve graded workbook contrasts while correcting one native worker interruption."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        case = old["harness"]
        method = old["algorithm"]["name"]
        editor, finding = "worker-000002", "worker-000007"
        prefix_keys = {"directory", "manifest_sha256", "rse_editor_prefix"}
        extension = binding.get("extension")
        if (
            old["source"]["name"] != "rse-spreadsheetbench-verified" or method not in ("modular_rsi", "adas", "arbor")
            or digest(manifest) != binding["manifest_sha256"]
            or old["scope"] != "development_only" or old["formal_data_used"]
        ):
            raise ValueError("Expected an interrupted native RSE workbook run")
        source_ceiling = extension and extension.get("unbilled_source_ceiling") is True
        prefaced_analysis = extension and extension.get("normalize_prefaced_analysis") is True
        second_edit = extension and (method, case) == ("modular_rsi", "openclaw") and set(extension) == {
            "directory", "manifest_sha256", "terminal_editor", "editor_result_sha256",
            "withhold_full_file_write", "preceding",
        } and extension["terminal_editor"] == "worker-000007" and extension["withhold_full_file_write"] is True
        narrowed_retry = extension and (method, case) == ("modular_rsi", "pi") and set(extension) == {
            "directory", "manifest_sha256", "terminal_editor", "editor_result_sha256", "continued_turn_sha256",
            "keep_narrowed_tools",
        } and extension["terminal_editor"] == "worker-000011" and extension["keep_narrowed_tools"] is True
        if second_edit and (not isinstance(extension["preceding"], dict)
                            or extension["preceding"].get("normalize_prefaced_analysis") is not True):
            raise ValueError("The workbook edit must follow its sealed analysis continuation")
        if source_ceiling and ((method, case) != ("modular_rsi", "miniagent") or set(extension) != {
            "directory", "manifest_sha256", "preceding", "unbilled_source_ceiling",
        }):
            raise ValueError("Unknown workbook budget extension")
        if prefaced_analysis and (
            (method, case) != ("modular_rsi", "openclaw") or set(extension) != {
                "directory", "manifest_sha256", "terminal_editor", "editor_result_sha256",
                "normalize_prefaced_analysis",
            } or extension["terminal_editor"] != "worker-000004"
        ):
            raise ValueError("Unknown archived workbook analysis extension")
        if not (source_ceiling or prefaced_analysis or second_edit or narrowed_retry) and extension is not None and (set(extension) != {
            "directory", "manifest_sha256", "terminal_editor", "editor_result_sha256", "withhold_full_file_write",
        } or extension["withhold_full_file_write"] is not True):
            raise ValueError("Unknown workbook editor extension")
        if recipe["budget"] != old["budget"]:
            budget = recipe["budget"]
            added_requests = budget["requests"] - old["budget"]["requests"]
            if (not extension or not 0 < added_requests <= 400
                    or budget != {**old["budget"], "requests": budget["requests"]}):
                raise ValueError("Only a bounded request extension is allowed for the sealed workbook editor")
            recipe = {**recipe, "budget": old["budget"]}
        base = {key: value for key, value in binding.items() if key != "extension"}
        if (method, case) == ("adas", "opencode") and extension is None and set(base) == prefix_keys | {"editor_rejection"}:
            proposer = "worker-000001"
            if (binding["editor_rejection"] != proposer
                    or not _read(run / "invocations" / proposer / "input.json")["prompt"].startswith("[ADAS: propose]")):
                raise ValueError("Expected the archived ADAS proposer")
            self.archive = _RSESourceArchive(run, old, 1, rejected=f"{proposer}-0022", labels=("seed",))
            super().__init__(base, recipe, image, upstream, archived_source=self.archive)
            tail = self.tails[proposer]
            if tail.edits or tail.remaining != 1:
                raise ValueError("Expected an untouched ADAS checkout at its final turn")
            tail.finish_text_only()
        elif (method == "arbor" and case in {"openclaw", "hermes"} and extension is None
              and set(base) == prefix_keys | {"editor_rejection"}):
            executor = {"openclaw": "worker-000004", "hermes": "worker-000005"}[case]
            if (binding["editor_rejection"] != executor
                    or not _read(run / "invocations" / executor / "input.json")["prompt"].startswith("[Arbor: execute]")):
                raise ValueError("Expected the archived Arbor executor")
            self.archive = _RSESourceArchive(
                run, old, 3, rejected=f"{executor}-0015", labels=("baseline-train", "baseline-dev"),
            )
            super().__init__(base, recipe, image, upstream, archived_source=self.archive)
            self._compact_interrupted_edit()
        elif ((method, case) == ("modular_rsi", "miniagent") and set(base) == prefix_keys | {"editor_rejection"}
                and binding["editor_rejection"] == editor
                and _read(run / "invocations" / editor / "input.json")["prompt"].startswith("[ModularRSI: edit]")):
            self.archive = _RSESourceArchive(run, old, 2, rejected=f"{editor}-0011")
            super().__init__(base, recipe, image, upstream, archived_source=self.archive)
            self._compact_interrupted_edit()
        elif (method == "modular_rsi" and case in {"openclaw", "hermes", "pi"}
              and (extension is None or prefaced_analysis or second_edit or narrowed_retry)
              and set(base) == prefix_keys | {"editor_rejection"}):
            stage, count, last_turn = {
                "openclaw": ("worker-000002", 2, 7),
                "hermes": ("worker-000007", 8, 10),
                "pi": ("worker-000011", 14, 16),
            }[case]
            if (base["editor_rejection"] != stage
                    or not _read(run / "invocations" / stage / "input.json")["prompt"].startswith("[ModularRSI: edit]")):
                raise ValueError("Expected the interrupted ModularRSI checkout")
            self.archive = _RSESourceArchive(run, old, count, rejected=f"{stage}-{last_turn:04d}")
            super().__init__(base, recipe, image, upstream, archived_source=self.archive)
            tail = self.tails[stage]
            if case != "hermes":
                self._compact_interrupted_edit()
            elif (not tail.truncated or tail.edits
                  or [row["function"]["name"] for row in tail.rejected_tools] != ["shell"]
                  or len(tail.rejected_tools[0]["function"]["arguments"]) <= 32768):
                raise ValueError("Expected the original large-shell output truncation")
        elif ((method, case) == ("modular_rsi", "codex") and extension is None
              and set(base) == prefix_keys | {"worker_reply_repair"}
              and base["worker_reply_repair"] == {"invocation": "worker-000001", "rule": "identical_json_repeat"}):
            self.archive = _RSESourceArchive(run, old, 2, response_protocol="responses")
            super().__init__(base, recipe, image, upstream, archived_source=self.archive)
        elif ((method, case) == ("modular_rsi", "opencode") and set(base) == prefix_keys | {"finding_retry"}
              and binding["finding_retry"] == finding
              and _read(run / "status.json")["error"] == "finding must cite an editable file and supplied tasks"):
            self.archive = _RSESourceArchive(run, old, 8)
            retry = _MissingFindingField(run, finding, self.archive.requests)
            super().__init__(base, recipe, image, upstream, archived_source=self.archive,
                             terminal_worker=(finding, retry))
        else:
            raise ValueError("Unsupported RSE workbook worker interruption")
        if extension:
            extend_prefix(self, extension, recipe, archived_source=self.archive)
            if source_ceiling:
                self.miniagent_prefix = self.archive.budget_boundary
                self.history_event_count = self.miniagent_prefix.history_event_count
            elif not (prefaced_analysis or narrowed_retry):
                self._compact_interrupted_edit()
        self.compact_new_edits = True
        if self.archive.counts:
            raise ValueError("Unconsumed paid workbook contrast invocations")

    def _compact_interrupted_edit(self):
        tail, = self.tails.values()
        if not tail.truncated or tail.edits or not tail.long_write:
            raise ValueError("Expected a truncated large write and an unchanged editor checkout")
        tail.withhold_full_file_writes()

    def verify_history(self, directory):
        self._record_history(directory, "continued-rse-editor.json")


class RSEWorkbookDigestPrefix(_RSEWorkbookArchivedPrefix):
    """Resume the rejected digest while retaining every graded Codex workbook."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        stage = "worker-000009"
        if (set(binding) != {"directory", "manifest_sha256", "rse_workbook_digest_prefix", "digest_evidence_rejection"}
                or digest(manifest) != binding["manifest_sha256"] or binding["digest_evidence_rejection"] != stage
                or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
                != ("rse-spreadsheetbench-verified", "rrsi", "codex")
                or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]):
            raise ValueError("Expected the archived RSE workbook digest rejection")
        self.archive = _RSESourceArchive(run, old, 4, labels=("baseline",), response_protocol="responses")
        super().__init__(binding, recipe, image, upstream, archived_source=self.archive)
        if self.archive.counts:
            raise ValueError("Missing settled RSE workbook source requests")
        tail = self.tails[stage]
        tail.verified_feedback = tail.SHORT_QUOTE_GUIDANCE
        self.witness = tail.witness

    def verify_history(self, directory):
        self._record_history(directory, "continued-rse-digest.json", digest=self.witness)
