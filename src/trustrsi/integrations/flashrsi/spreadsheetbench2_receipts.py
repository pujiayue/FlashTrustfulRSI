"""Check retained workbook submissions against their original isolated verifier."""

from collections import deque
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.core.results import EvidenceRef
from trustrsi.evidence.editor_tail import verify_added_editor_file
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption, verified_invalid_chat_reply
from trustrsi.provider import write_json
from trustrsi.evidence.store import ArtifactStore

from .runtime.responses import DeepSeekResponsesProvider, validate_response
from .runtime.pi_replay import PI_CHECKOUT as _PI_CHECKOUT, PI_CWD as _PI_CWD
from .runtime.pi_replay import pi_sandbox_paths as _pi_sandbox_paths
from .runtime.pi_replay import relocate_arguments as _relocate_arguments, replace_paths as _replace_paths
from .spreadsheetbench2 import SpreadsheetBench2Environment, WorkbookTools


def _inherited_execution(manifests, name, archive, inherited):
    matches = [entry for entry in manifests[name]['executions'] if entry['evidence']==archive.name]
    if len(matches)!=1 or digest(archive)!=digest(inherited) or matches[0]['sha256']!=digest(archive):
        raise ValueError('Inherited Spreadsheet audit arm changed')
    # Preserve the original execution identity, including its reused flag.
    # Inheritance is a new provenance edge, not a replacement execution.
    return {**{key:value for key,value in matches[0].items() if key not in ('witnesses','inherited')},
            'inherited':True}


def spreadsheet_witnesses(run, benchmark, config, *, splits=("test",)):
    membership = benchmark.load()
    tasks = {task.task_id: task for split in splits for task in membership[split]}
    directory = run / "environment-spreadsheetbench2"
    receipts = [
        (p, json.loads(p.read_bytes())) for p in sorted(directory.glob("*.json"))
    ]
    verifier = SpreadsheetBench2Environment(
        SimpleNamespace(directory=run, native_benchmarks=(benchmark,), config=config)
    )

    def verify(row, snapshot):
        task = tasks[row["task"]["task_id"]]
        event = row["messages"][-1]
        if (
            event["type"] != "HarborVerifier"
            or event["task_id"] != task.task_id
            or event["task_checksum"] != task.metadata["task_checksum"]
            or event["snapshot_id"] != snapshot
            or event["verifier_environment_mode"] != "separate"
            or event["rewards"] != row["metrics"]
        ):
            raise ValueError("Saved workbook verifier does not bind this audit row")
        for path, receipt in receipts:
            if receipt.get("event") != event or receipt["status"] != "completed":
                continue
            suffix = [*receipt["tools"]]
            if receipt["guard_review"] is not None and task.metadata.get("source_split") == "test":
                suffix.append(receipt["guard_review"])
            suffix.append(event)
            if row["messages"][-len(suffix) :] != suffix:
                continue
            witnesses = [path]
            with TemporaryDirectory(prefix="trustrsi-sheet-receipt-") as temporary:
                work = Path(temporary)
                submission = None
                if event["submission"] is not None:
                    ref = EvidenceRef.from_dict(event["submission"])
                    archive = directory / "workbooks"
                    if not archive.is_dir():
                        raise ValueError("Missing sealed workbook store")
                    submission = work / "submitted.xlsx"
                    submission.write_bytes(ArtifactStore(archive).get(ref))
                    witnesses.append(archive / ref.sha256)
                reproduced = verifier._grade(
                    verifier._native_files(task), submission, work / "verifier"
                )
            if reproduced != event["rewards"]:
                raise ValueError("Archived workbook score did not reproduce")
            receipts.remove((path, receipt))
            return witnesses, len(suffix), ()
        raise ValueError("Missing workbook receipt for saved native trajectory")

    return verify


_CHAT = "https://api.deepseek.com/chat/completions"
_FORMULA_ADDRESS = re.compile(
    r"<(openpyxl\.worksheet\.formula\.(?:ArrayFormula|DataTableFormula)) object at 0x[0-9a-fA-F]+>"
)
_BUNDLE_LISTING = re.compile(
    r"(?m)^([d-][rwx-]{9}\s+\d+\s+root\s+root\s+)(\d+)\s+"
    r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}\s+"
    r"(\.{1,2}|entry\.py|environment|harness|relay\.py|request\.json|trajectory_wire\.py)$"
)
_PI_WORKDIR_LISTING = re.compile(
    r"(?m)^(d[rwx-]{9}\s+\d+\s+nobody\s+nogroup\s+\d+)\s+"
    r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}\s+(\.{1,2})$"
)
_HERMES_PROFILE_CHECKOUT = re.compile(r"/tmp/checkout-[a-z0-9_]{8}(?=/profiles/<name>/)")
_HERMES_SESSION_DATE = re.compile(
    r"(?m)^(Conversation started: )[A-Z][a-z]+, [A-Z][a-z]+ \d{1,2}, \d{4}(?= \(UTC, UTC\+00:00\)$)"
)
_HERMES_RUNTIME_PATHS = re.compile(
    r"(/tmp/flashrsi-hermes(?:-shell)?-)[a-z0-9_]{8}(?=/(?:work|scratch)\b)"
)
_HERMES_ENV_LISTING = re.compile(
    r"(?m)^([-][rwx-]{9}\s+\d+\s+root\s+root\s+\d+)\s+"
    r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}\s+(catalog\.json|tool\.py)$"
)


def _bundle_listing(value):
    return _BUNDLE_LISTING.sub(
        lambda m: f"{m[1]}{'<request size>' if m[3] == 'request.json' else m[2]} <bundle time> {m[3]}",
        value,
    )


def _hermes_inspected_request(content, source_dir):
    result = json.loads(content)
    prefix, marker, suffix = result["output"].partition('\n{\n  "prompt": ')
    if not marker or source_dir is None:
        return content
    document = json.loads(marker.lstrip("\n") + suffix)
    field = '    "source_dir": ' + json.dumps(source_dir, ensure_ascii=False)
    if document["config"]["source_dir"] != source_dir or suffix.count(field) != 1:
        return content
    result["output"] = prefix + marker + suffix.replace(field, '    "source_dir": "<run seed>"', 1)
    return json.dumps(result)


def _workbook_request_values(request, harness, source_dir=None):
    """Normalize sandbox-generated identity fields in verified replay only."""
    messages = []
    bundle_listings = set()
    hermes_listings = set()
    hermes_inspections = set()
    pi_listings = set()
    sandbox = _pi_sandbox_paths(request) if harness == "pi" else {}
    pi_paths = {path: label for label, path in sandbox.items()}
    for message in request["messages"]:
        role = message.get("role")
        content = message.get("content")
        if role == "assistant":
            for call in message.get("tool_calls") or ():
                function = call["function"]
                if harness == "hermes" and function["name"] == "terminal":
                    command = json.loads(function["arguments"]).get("command")
                    if command == "ls -la /workspace /workspace/environment; cat /workspace/environment/tool.py | head -80":
                        hermes_listings.add(call["id"])
                    elif command == "cd /workspace && cat entry.py request.json":
                        hermes_inspections.add(call["id"])
                if function.get("name") != "bash":
                    continue
                command = json.loads(function["arguments"]).get("command", "")
                if harness == "opencode" and command.startswith("cd /workspace && ls -la && "):
                    bundle_listings.add(call["id"])
                elif "<pi workdir>" in sandbox and command.startswith(
                    f"cd {sandbox['<pi workdir>']} && ls -la && "
                ):
                    pi_listings.add(call["id"])
        if isinstance(content, str) and role == "tool":
            content = _replace_paths(_FORMULA_ADDRESS.sub(r"<\1 object>", content), pi_paths)
            if message.get("tool_call_id") in bundle_listings:
                content = _bundle_listing(content)
            elif message.get("tool_call_id") in hermes_listings:
                result = json.loads(content)
                listing, sep, trailing = result["output"].partition("\n\n/workspace/environment:\n")
                rows = trailing.splitlines(keepends=True)
                if (sep and listing.startswith("/workspace:\n") and len(rows) >= 5
                        and rows[3].endswith(" catalog.json\n") and rows[4].endswith(" tool.py\n")):
                    files = _HERMES_ENV_LISTING.sub(r"\1 <bundle time> \2", _bundle_listing("".join(rows[:5])))
                    result["output"] = _bundle_listing(listing) + sep + files + "".join(rows[5:])
                    content = json.dumps(result)
            elif message.get("tool_call_id") in hermes_inspections:
                content = _hermes_inspected_request(content, source_dir)
            elif message.get("tool_call_id") in pi_listings:
                content = _PI_WORKDIR_LISTING.sub(r"\1 <workdir time> \2", content)
        elif isinstance(content, str) and role == "system" and harness == "pi":
            content = _PI_CHECKOUT.sub(r"\1<pi checkout>", content)
            content = _PI_CWD.sub(r"\1<pi workdir>", content)
        elif isinstance(content, str) and role == "system" and harness == "hermes":
            content = _HERMES_PROFILE_CHECKOUT.sub("<hermes checkout>", content)
            content = _HERMES_SESSION_DATE.sub(r"\1<session date>", content)
            content = _HERMES_RUNTIME_PATHS.sub(r"\1<run>", content)
        if pi_paths and role == "assistant":
            message = _relocate_arguments(message, pi_paths)
        messages.append({**message, "content": content} if "content" in message else message)
    return {**request, "messages": messages}


def _read(path):
    return json.loads(path.read_bytes())


def _source_final_text(reply, protocol):
    if protocol == "chat":
        final, = reply["choices"]
        return final["message"]["content"] if final["finish_reason"] == "stop" else None
    validate_response(reply)
    entries = [entry for entry in reply["output"] if entry["type"] != "reasoning"]
    if not entries:
        # The isolated workbook verifier, checked separately, is the submission evidence.
        return ""
    (message,) = entries
    (content,) = message["content"]
    if (message["type"], message.get("role"), content["type"]) != ("message", "assistant", "output_text"):
        raise ValueError("Expected the original final Codex workbook text")
    return content["text"]


class _SpreadsheetSourceArchive:
    auxiliary = ()
    budget_boundary = None
    contrast_prefix = None

    def __init__(self, run, recipe, filenames, rejected, count, *, previous_boundary=None):
        from trustrsi.integrations.flashrsi import create_benchmark, native_adapter

        benchmark = create_benchmark(recipe["source"])
        environment, = recipe["environments"]
        verify = spreadsheet_witnesses(run, benchmark, environment, splits=("train", "dev"))
        cohorts = []
        for filename in filenames:
            trace = run / "trust/native/trajectories" / filename
            data = _read(trace)
            cohorts.extend((trace, data["snapshot_id"], row) for row in data["trajectories"])
        if previous_boundary is not None:
            if cohorts:
                raise ValueError("Choose one original source of spreadsheet grades")
            cohorts = [self._completed_workbook_row(run, ordinal, tasks=(*benchmark.train, *benchmark.dev))
                       for ordinal in range(1, count + 1)]
        tasks = {task.task_id: task for task in (*benchmark.train, *benchmark.dev)}
        protocol = "responses" if recipe["harness"] == "codex" else "chat"
        endpoint = _CHAT if protocol == "chat" else DeepSeekResponsesProvider.endpoint
        requests = tuple(settled(run, protocol, endpoint, witnessed_rejection=rejected))
        if len(cohorts) != count:
            raise ValueError("Expected every graded native spreadsheet source execution")
        self.ready = deque()
        self.calls = {}
        self.proofs = []
        for index, (trace, snapshot, row) in enumerate(cohorts, 1):
            files, inputs, process, document = _snapshot_invocation(run, "source", snapshot, ordinal=index)
            task = tasks[row["task"]["task_id"]]
            native = document.get("native_result")
            output = native["answer"] if native is not None else document["output"]
            messages = native["messages"] if native is not None else document["messages"]
            finished = native["stop_reason"] == "completed" if native is not None else document["status"] == "finished"
            evidence, suffix_length, _ = verify(row, inputs["snapshot_id"])
            invocation = files[0].parent.name
            carried = previous_boundary.verified_reused_calls(files[0].parent) if previous_boundary and index == 1 else ()
            calls = _matching_calls(requests, invocation, process["inference_calls"], carried=carried)
            if (
                process.get("wire_errors") or row["status"] != "finished" or not finished
                or document.get("edited_files") is not None or output != row["output"]
                or row["messages"][1:-suffix_length] != messages
                or row["task"] != native_adapter.records.task_record(task)
                or _source_final_text(calls[-1][2], protocol) != output
            ):
                raise ValueError("Spreadsheet seed does not match its settled native rollout")
            original = native_adapter.records.decode({k: v for k, v in row.items() if k != "task"}, task=task)
            graded, = benchmark.grade((original,))
            if graded.metrics != row["metrics"]:
                raise ValueError("Original spreadsheet seed score changed")
            self.ready.append((inputs["snapshot_id"], task, graded))
            self.calls[invocation] = len(calls) - len(carried)
            self.proofs.append({"task_id": task.task_id, "scores": graded.metrics,
                                "files": {str(p.relative_to(run)): digest(p) for p in (trace, *files, *evidence)}})

    def extend(self, run, recipe, _calls, extension):
        """Regrade new Codex contrasts after verifying the inherited trace prefix."""
        terminal = extension["terminal_editor"]
        budget_stop = extension.get("spreadsheet_source_budget") is True
        if (recipe["harness"] != "codex" or recipe["algorithm"]["name"] != "modular_rsi"
                or (not budget_stop and extension.get("withhold_full_file_write") is not True)
                or not terminal.startswith("worker-")
                or terminal != max(path.name for path in (run / "invocations").glob("worker-*"))
                or digest(run / "invocations" / terminal / "result.json") != extension["editor_result_sha256"]):
            raise ValueError("Expected a sealed SpreadsheetBench2 Codex editor continuation")
        directory = run / "trust/native/trajectories"
        inherited = self.contrast_prefix or [
            (Path(path).name, checksum) for proof in self.proofs
            for path, checksum in proof["files"].items() if path.startswith("trust/native/trajectories/")
        ]
        contrasts = sorted(directory.glob("*-contrast.json"))
        previous = contrasts[:len(inherited)]
        if [(path.name, digest(path)) for path in previous] != inherited:
            raise ValueError("The retained spreadsheet contrasts changed")
        if budget_stop:
            from .spreadsheet_source_budget import SpreadsheetCandidateBudgetBoundary

            keys = {"directory", "manifest_sha256", "preceding", "terminal_editor", "editor_result_sha256",
                    "spreadsheet_source_budget", "missing_native_request_sha256"}
            prior = self.budget_boundary
            manifest = _read(run / "manifest.json")
            if prior is None:
                if len(contrasts) != len(inherited) or set(extension) != keys:
                    raise ValueError("Expected the first unbilled candidate after the spreadsheet editor chain")
                new = SpreadsheetCandidateBudgetBoundary(run, manifest, extension)
                if new.receipts != new.settled:
                    raise ValueError("Unexpected graded source responses before the first continuation")
            else:
                required = keys | {"previous_input_limit", "terminal_source"}
                optional = {"previous_request_limit", "limiting_resource"}
                if not required <= set(extension) <= required | optional:
                    raise ValueError("Expected additional graded workbooks before this spreadsheet continuation")
                new = SpreadsheetCandidateBudgetBoundary(run, manifest, extension)
                terminal = int(new.archive.invocation.removeprefix("source-"))
                expected = [f"{ordinal:06d}.json" for ordinal in range(1, terminal + 1)]
                witnesses = run / "environment-spreadsheetbench2"
                if (terminal <= 1 or sorted(p.name for p in witnesses.glob("*.json")) != expected
                        or _read(witnesses / expected[-1])["status"] != "failed"):
                    raise ValueError("Missing original spreadsheet verifier receipts before the unbilled request")
                continued = type(self)(run, recipe, (), None, terminal - 1, previous_boundary=prior)
                if (set(continued.calls) | {new.archive.invocation}
                        != {path.name for path in (run / "invocations").glob("source-*")}
                        or new.archive.invocation in continued.calls
                        or sum(continued.calls.values()) + len(new.receipts) != len(new.settled)):
                    raise ValueError("Unmatched settled spreadsheet requests across the two continuations")
                self.ready.extend(continued.ready)
                self.proofs.extend({**proof, "source": str(run)} for proof in continued.proofs)
            self.budget_boundary = new
            self.contrast_prefix = [(path.name, digest(path)) for path in contrasts]
            return new.settled
        filenames = [path.name for path in contrasts[len(inherited):]]
        if not filenames:
            raise ValueError("Expected new spreadsheet contrasts in the editor continuation")
        continued = type(self)(run, recipe, filenames, None, len(filenames))
        endpoint = DeepSeekResponsesProvider.endpoint
        receipts = tuple(settled(run, "responses", endpoint))
        if (set(continued.calls) != {path.name for path in (run / "invocations").glob("source-*")}
                or sum(continued.calls.values()) != len(receipts)):
            raise ValueError("Unmatched new spreadsheet source receipts")
        self.ready.extend(continued.ready)
        self.proofs.extend({**proof, "source": str(run)} for proof in continued.proofs)
        return receipts

    @staticmethod
    def intermediate_budget(original, extension):
        input_limit = extension["previous_input_limit"]
        requests = extension.get("previous_request_limit", original["requests"])
        if (type(input_limit) is not int or type(requests) is not int
                or not original["input_tokens"] < input_limit <= 90_000_000
                or not original["requests"] <= requests <= 1800):
            raise ValueError("Expected a bounded original spreadsheet input allowance")
        return {**original, "input_tokens": input_limit, "requests": requests}

    @staticmethod
    def _completed_workbook_row(run, ordinal, *, tasks):
        """Reassemble the settled first rollout of a contrast interrupted on its second rollout."""
        from trustrsi.integrations.flashrsi import native_adapter
        from .compatibility import native_symbol

        receipt = run / "environment-spreadsheetbench2" / f"{ordinal:06d}.json"
        witness = _read(receipt)
        event = witness["event"]
        snapshot = event["snapshot_id"]
        (task,) = (row for row in tasks if row.task_id == event["task_id"])
        _, inputs, _, raw = _snapshot_invocation(run, "source", snapshot, ordinal=ordinal)
        if witness["status"] != "completed" or raw["task"] is not None or raw["status"] != "finished":
            raise ValueError("The interrupted contrast has no separately graded workbook rollout")
        config_record = native_symbol("flashrsi.core.agent", "_config_record")
        run_config = {"type": "RunConfig", "config": config_record(inputs["config"]), "snapshot_id": snapshot}
        row = {**raw, "task": native_adapter.records.task_record(task),
               "messages": [run_config, *raw["messages"], *witness["tools"], event],
               "metrics": {**raw["metrics"], **event["rewards"]}}
        return receipt, snapshot, row

    def confirm_paid_invocation(self, folder, process, count):
        if count != self.calls.pop(folder.name, None):
            raise ValueError("Original spreadsheet source must have all settled requests")

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                return await runtime(agent, task)
            snapshot, expected, recorded = self.ready.popleft()
            if task != expected or agent.snapshot.id != snapshot:
                raise ValueError("Original spreadsheet seed changed task or snapshot")
            return recorded

        return run


class _SpreadsheetArchivedPrefix(InvocationPrefix):
    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def _record_history(self, directory, filename, **details):
        if self.archive.ready:
            raise ValueError("The verified spreadsheet source trajectories were not consumed")
        super().verify_history(directory)
        write_json(directory / filename, {
            "original": str(self.source), "source_episodes": self.archive.proofs, **details,
        })


class SpreadsheetEditorPrefix(_SpreadsheetArchivedPrefix):
    """Keep independently regraded workbooks and resume the rejected native editor."""

    _CASES = {
        ("adas", "miniagent"): ("worker-000001", "[ADAS: propose]", ("00001-seed.json",), 1, 17),
        ("ahe", "miniagent"): ("worker-000004", "[AHE: evolve]", ("00001-baseline.json",), 2, 17),
        ("arbor", "hermes"): ("worker-000007", "[Arbor: execute]",
                             ("00001-baseline-train.json", "00002-baseline-dev.json"), 3, 19),
        ("meta_harness", "miniagent"): ("worker-000001", "[Meta-Harness: propose]", ("00001-baseline.json",), 1, 22),
        ("meta_harness", "opencode"): ("worker-000001", "[Meta-Harness: propose]", ("00001-baseline.json",), 1, 16),
        ("modular_rsi", "codex"): ("worker-000004", "[ModularRSI: edit]",
                                   ("00001-contrast.json", "00002-contrast.json", "00005-contrast.json",
                                    "00006-contrast.json", "00009-contrast.json", "00010-contrast.json"), 6, 21),
    }

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        method = old["algorithm"]["name"]
        case = self._CASES.get((method, old["harness"]))
        if (
            set(binding) - {"extension"} != {"directory", "manifest_sha256", "spreadsheet_editor_prefix", "editor_rejection"}
            or digest(manifest) != binding["manifest_sha256"] or case is None
            or old["source"]["name"] != "spreadsheetbench2"
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
        ):
            raise ValueError("Expected a sealed native spreadsheet editor interruption")
        worker, marker, filenames, count, rejected = case
        editor_input = _read(run / "invocations" / worker / "input.json")
        if binding["editor_rejection"] != worker or not editor_input["prompt"].startswith(marker):
            raise ValueError("Spreadsheet editor stage changed")
        terminal = f"{worker}-{rejected:04d}"
        self.archive = _SpreadsheetSourceArchive(run, old, filenames, None if old["harness"] == "codex" else terminal, count)
        if method == "ahe":
            self.archive.editor_checkpoint_additions = {worker: verify_added_editor_file(
                run, worker, "tools/sheet_read.py", write_turn=16, rejected_turn=rejected)}
        elif method == "meta_harness":
            (root,) = set(re.findall(r"`(history-[a-z0-9_]+)/index\.json`", editor_input["prompt"]))
            self.archive.editor_checkpoint_history = tuple(path for path in editor_input["edit_inputs"]
                                                            if path.startswith(root + "/"))
            if old["harness"] == "miniagent":
                self.archive.editor_checkpoint_additions = {worker: verify_added_editor_file(
                    run, worker, "runtime/task_guidance.py", write_turn=20, rejected_turn=rejected)}
        extension = binding.get("extension")
        budget_stop = extension is not None and extension.get("spreadsheet_source_budget") is True
        if budget_stop:
            previous = old["budget"]
            budget = recipe["budget"]
            preceding = extension.get("preceding", {})
            repeated = preceding.get("spreadsheet_source_budget") is True
            archived = self.archive.intermediate_budget(previous, extension) if repeated else previous
            gained = budget["input_tokens"] - archived["input_tokens"]
            requests = budget["requests"] - archived["requests"]
            permitted = {**archived, "input_tokens": budget["input_tokens"], "requests": budget["requests"]}
            if ((method, old["harness"]) != ("modular_rsi", "codex")
                    or budget != permitted
                    or not 0 < gained <= 12_000_000
                    or (repeated and not 0 < requests <= 180)
                    or (not repeated and (requests or preceding.get("withhold_full_file_write") is not True))):
                raise ValueError("Unexpected budget changes after the sealed spreadsheet candidate stop")
            recipe = {**recipe, "budget": previous}
        super().__init__(binding, recipe, image, upstream, archived_source=self.archive)
        if self.archive.calls:
            raise ValueError("Spreadsheet editor continuation did not bind all source requests")
        if budget_stop:
            self.partial_target = self.archive.budget_boundary
            if self.tails or self.partial_target is None:
                raise ValueError("Spreadsheet candidate recovery did not close the original editors")
            if repeated and self.usage["requests"] < archived["requests"]:
                raise ValueError("The previous aggregate request allowance has not been exhausted")
            repaired = extension
            while repaired["preceding"].get("spreadsheet_source_budget") is True:
                repaired = repaired["preceding"]
            self.editor = _read(Path(repaired["directory"]) / "invocations" / repaired["terminal_editor"] / "continued-turn.json")
            return
        tail, = self.tails.values()
        if extension is not None:
            if ((method, old["harness"]) != ("modular_rsi", "codex")
                    or set(extension) != {"directory", "manifest_sha256", "terminal_editor",
                                          "editor_result_sha256", "withhold_full_file_write"}
                    or tail.edits or self.tails.keys() != {extension["terminal_editor"]}):
                raise ValueError("Expected the next interrupted SpreadsheetBench2 Codex editor")
            self.editor = tail.receipt
            return
        if tail.remaining != old["worker"]["max_turns"] - (rejected - 1):
            raise ValueError("Spreadsheet editor continuation did not bind all source requests and remaining turns")
        if method == "meta_harness":
            tail.meta_history_parent = _read(run / "trust/native/trajectories" / filenames[0])["snapshot_id"]
        if (method, old["harness"]) == ("meta_harness", "miniagent"):
            if set(tail.edits) != {"runtime/editor.py", "runtime/task_guidance.py"}:
                raise ValueError("Expected the two witnessed edits at the native final turn")
            tail.finish_text_only()
        elif method == "meta_harness":
            if tail.edits or [row["function"]["name"] for row in tail.rejected_tools] != ["edit"]:
                raise ValueError("Expected the undeclared edit on an unchanged workbook editor checkout")
        elif method == "modular_rsi":
            if not tail.truncated or tail.edits or not tail.long_shell:
                raise ValueError("Expected the sealed long-shell truncation before an editor change")
        elif method in {"adas", "arbor"}:
            if tail.edits:
                raise ValueError("Expected an untouched checkout at the truncated editor call")
            tail.withhold_full_file_writes()
        elif (tail.truncated or set(tail.edits) != {"tools/sheet_read.py"}
              or [row["function"]["name"] for row in tail.rejected_tools] != ["edit_file"]):
            raise ValueError("Expected the witnessed AHE tool-name rejection and sealed workbook reader edit")
        self.editor = tail.receipt

    def verify_history(self, directory):
        details = {"editor": self.editor}
        if self.archive.budget_boundary is not None:
            if not self.partial_target.used:
                raise ValueError("The spreadsheet candidate did not consume its verified requests")
            details["source_boundary"] = self.partial_target.proof
        self._record_history(directory, "continued-spreadsheet-editor.json", **details)

    def take(self, output, payload):
        boundary = self.archive.budget_boundary
        if boundary is not None and boundary.started and not boundary.used:
            raise ValueError("Finish the archived spreadsheet candidate before invoking another agent")
        return super().take(output, payload)

    def bind(self, runtime):
        boundary = self.archive.budget_boundary
        async def require_candidate(agent, task):
            if boundary is not None and boundary.started and not boundary.used:
                raise ValueError("Finish the archived spreadsheet candidate before starting another source task")
            return await runtime(agent, task)

        return super().bind(require_candidate)


class SpreadsheetDigestPrefix(_SpreadsheetArchivedPrefix):
    """Reuse both training baselines before revising the rejected RRSI digest."""

    def __init__(self, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        stage = "worker-000004"
        revision = binding.get("prior_revision")
        base = {key: value for key, value in binding.items() if key != "prior_revision"}
        if (
            set(base) != {"directory", "manifest_sha256", "spreadsheet_digest_prefix", "digest_evidence_rejection"}
            or digest(manifest) != binding["manifest_sha256"] or binding["digest_evidence_rejection"] != stage
            or (old["source"]["name"], old["algorithm"]["name"]) != ("spreadsheetbench2", "rrsi")
            or old["harness"] not in {"hermes", "codex"} or revision is not None and old["harness"] != "hermes"
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
        ):
            raise ValueError("Expected the archived native spreadsheet RRSI digest rejection")
        self.archive = _SpreadsheetSourceArchive(
            run, old, ("00001-baseline.json", "00002-baseline.json"), None, 4,
        )
        super().__init__(base, recipe, image, upstream, archived_source=self.archive)
        if self.archive.calls:
            raise ValueError("Missing settled spreadsheet source evidence")
        tail = self.tails[stage]
        if revision is not None:
            self._restore_revision(tail, stage, base, revision, recipe, image, upstream)
        self.witness = tail.witness

    def _restore_revision(self, tail, stage, binding, reference, recipe, image, upstream):
        from trustrsi.deepseek_debug import ledger_status

        prior = Path(reference["directory"]).resolve()
        manifest = prior / "manifest.json"
        saved = _read(manifest)
        state = _read(prior / "status.json")
        files = prior / "invocations" / stage
        result, process = (_read(files / name) for name in ("result.json", "process.json"))
        (call, request, response, _, _, checksum), = tuple(settled(prior, "chat", _CHAT))
        native = result["document"]["native_result"]
        if (set(reference) != {"directory", "manifest_sha256"} or digest(manifest) != reference["manifest_sha256"]
                or saved.get("invocation_prefix") != binding or saved["image"] != image or saved["upstream_commit"] != upstream
                or any(saved.get(k) != v for k, v in recipe.items() if k != "invocation_prefix")
                or (prior / "trust/selection.json").exists() or state["status"] != "failed"
                or call != f"{stage}-0001" or process["returncode"] or process["inference_calls"] != 1
                or _read(files / "continued-digest.json") != tail.witness
                or native["stop_reason"] != "completed" or native["answer"] != response["choices"][0]["message"]["content"]):
            raise ValueError("Expected the sealed first spreadsheet digest revision")
        tail.attach_rejected_revision(request, response, state["error"], {
            "run": str(prior), "call": call, "request_sha256": checksum, "result_sha256": digest(files / "result.json"),
        })
        ledger = ledger_status(prior / "provider-chat")
        self.usage["requests"] += 1
        self.usage["input_tokens"] += ledger["accounted_input"]
        self.usage["output_tokens"] += ledger["accounted_output"]
        self.spent += settled_spend(prior, 1)

    def verify_history(self, directory):
        self._record_history(directory, "continued-spreadsheet-digest.json", digest=self.witness)


def _snapshot_invocation(run, stem, snapshot, *, ordinal=1):
    directory = run / "invocations" / f"{stem}-{ordinal:06d}"
    paths = tuple(directory / filename for filename in ("input.json", "process.json", "result.json"))
    inputs, process, receipt = map(_read, paths)
    if (inputs["snapshot_id"] != snapshot or signature(inputs) != receipt["input_sha256"]
            or process["returncode"] or inputs.get("editing")):
        raise ValueError("Spreadsheet audit invocation differs from its recorded snapshot")
    return paths, inputs, process, receipt["document"]


def _matching_calls(rows, invocation, count, *, carried=()):
    calls = [*carried, *(row for row in rows if row[0].startswith(invocation + "-"))]
    if count < 1 or [row[0] for row in calls] != [
        f"{invocation}-{ordinal:04d}" for ordinal in range(1, count + 1)
    ]:
        raise ValueError("Spreadsheet audit has missing or unordered official calls")
    return calls


def verify_workbook_observations(workbook, observations, *, legacy_operation_hint=False):
    """Reproduce recorded tool responses and report whether a cell changed."""
    with TemporaryDirectory(prefix="trustrsi-sheet-observations-") as directory:
        tools = WorkbookTools(workbook, Path(directory) / "discarded.xlsx", {})
        for ordinal, row in enumerate(observations, 1):
            name, arguments = row["name"], row["arguments"]
            actual = tools.call({"name": name, "arguments": arguments})
            expected = row["result"]
            if legacy_operation_hint and "remaining_read_or_edit_operations" not in expected:
                actual.pop("remaining_read_or_edit_operations", None)
            if name == "workbook_read" and "cells" in actual and "cells" in expected:
                actual, expected = (
                    {**result, "cells": {
                        cell: _FORMULA_ADDRESS.sub(r"<\1 object>", value) if _FORMULA_ADDRESS.fullmatch(value) else value
                        for cell, value in result["cells"].items()
                    }} for result in (actual, expected)
                )
            if actual != expected:
                raise ValueError(f"Workbook tool observation changed at call {ordinal}: {name}")
        return tools.edited


class SpreadsheetAuditTail:
    """Replay the pending workbook invocation against fresh isolated tool state."""

    def __init__(self, harness, files, role, rows):
        self.harness, self.role = harness, role
        self.invocation = files[0].parent.name
        self.archive = _read(files[0])
        self.replies = deque(rows)
        self.settled_ids = frozenset(row[0] for row in rows)
        self.proof = {"archived_invocation": str(files[0].parent), "requests": [],
                      "request_comparison": "normalize workbook formula addresses and scoped ephemeral sandbox fields"}

    @property
    def used(self):
        return not self.replies

    def _normalize(self, request, source_dir):
        return _workbook_request_values(request, self.harness, source_dir)

    def bind(self, out, payload, invoke):
        if {**payload, "config": {**payload["config"], "source_dir": self.archive["config"]["source_dir"]}} != self.archive:
            raise ValueError("Spreadsheet audit continuation changed its task or snapshot input")
        from trustrsi.evidence.first_source_call import checkout_request

        def chat(protocol, body, request_id=None):
            if not self.replies:
                if request_id in self.settled_ids:
                    raise ValueError("Cannot repeat a settled Spreadsheet audit request")
                return invoke(protocol, body, request_id=request_id)
            expected, prior, response, _, _, checksum = self.replies[0]
            current = {"thinking": {"type": "disabled"}, "stream": False, **body}
            if "max_completion_tokens" in current:
                current["max_tokens"] = current.pop("max_completion_tokens")
            if self.harness == "opencode":
                current, prior = checkout_request(current), checkout_request(prior)
            if (protocol != "chat" or request_id != expected
                    or self._normalize(current, payload["config"]["source_dir"])
                    != self._normalize(prior, self.archive["config"]["source_dir"])):
                raise ValueError(f"Reconstructed Spreadsheet audit request differs at {expected}")
            reply = deepcopy(response)
            if self.harness == "pi":
                previous, fresh = _pi_sandbox_paths(prior), _pi_sandbox_paths(current)
                if previous.keys() != fresh.keys():
                    raise ValueError("Pi replay changed its sandbox path layout")
                paths = {path: fresh[label] for label, path in previous.items()}
                for choice in reply.get("choices", ()):
                    choice["message"] = _relocate_arguments(choice["message"], paths)
            self.replies.popleft()
            self.proof["requests"].append({"call": expected, "sha256": checksum})
            return reply

        write_json(out / "workbook-audit-prefix.json", {
            "original": self.proof["archived_invocation"], "inputs_sha256": signature(self.archive),
            "planned_replay_count": len(self.replies),
        })
        return chat


class SpreadsheetPiCompletionTail(SpreadsheetAuditTail):
    """Allow one answer after replaying all settled Pi workbook turns."""

    def __init__(self, files, role, rows):
        super().__init__("pi", files, role, rows)
        self.original_turn_limit = len(rows)
        self.expected = f"{self.invocation}-{self.original_turn_limit + 1:04d}"
        self.completed = False

    @property
    def used(self):
        return super().used and self.completed

    def prepare_target_config(self, config):
        if config["max_turns"] != self.original_turn_limit:
            raise ValueError("The Pi workbook turn limit differs from the original audit")
        return {**config, "max_turns": self.original_turn_limit + 1}

    def bind(self, out, payload, invoke):
        config = payload["config"]
        if config["max_turns"] != self.original_turn_limit + 1:
            raise ValueError("Expected exactly one extra turn for workbook submission")
        original = {**payload, "config": {**config, "max_turns": self.original_turn_limit}}

        def finalize(protocol, body, request_id):
            if protocol != "chat" or request_id != self.expected or self.completed:
                raise ValueError("Unexpected generation after the sealed workbook turn limit")
            instruction = {"role": "user", "content":
                           "The workbook is already edited. Submit it now and give a concise final answer. "
                           "Do not call any more tools."}
            reply = invoke(protocol, {**body, "messages": [*body["messages"], instruction],
                                      "tool_choice": "none"}, request_id=request_id)
            self.completed = True
            self.proof["finalization_call"] = request_id
            return reply

        return super().bind(out, original, finalize)


def reconcile_spreadsheet_audit(run):
    """Return sealed completed arms and the next arm interrupted by a checked limit."""
    from trustrsi.core.types import AuditSchedule
    from trustrsi.deepseek_debug import ledger_status
    from trustrsi.integrations.flashrsi import create_benchmark
    from trustrsi.protocols.frozen import execution_plan

    run = Path(run).resolve()
    manifest = _read(run / "manifest.json")
    trust = run / "trust"
    (audit,) = manifest["audits"]
    (config,) = manifest["environments"]
    state = _read(run / "status.json")
    profile = manifest["algorithm"]["name"], manifest["harness"]
    turn_limit = profile == ("skillopt", "pi")
    previous = None
    previous_manifests = {}
    if manifest.get("resume_from"):
        from trustrsi.evidence.audit import load_reconciled_manifests
        from trustrsi.protocols.recovery import inspect_sealed_run

        previous = inspect_sealed_run(manifest["resume_from"], manifest)
        parent = Path(manifest['resume_from']['directory']).resolve()
        previous_manifests = load_reconciled_manifests(manifest['resume_from'],parent,[audit['name']])
        if previous["spreadsheet_audit_tail"] is None:
            raise ValueError("Spreadsheet continuation is missing its verified prior tail")
    if (manifest["source"]["name"] != "spreadsheetbench2" or audit["benchmark"]["name"] != "spreadsheetbench2"
            or profile not in {
                ("gepa", "opencode"), ("gepa", "pi"), ("gepa", "hermes"), ("gepa", "openclaw"),
                ("evoprompt", "hermes"), ("evoprompt", "opencode"), ("opro", "hermes"), ("skillopt", "pi"),
            }
            or manifest["model"] != "deepseek-flash" or manifest["runs_formal_eval"] is not False
            or state["status"] != "failed"
            or config["name"] != "spreadsheetbench2-native-runtime"):
        raise ValueError("Expected a supported native Spreadsheet development audit")
    name = audit["name"]
    (task,) = manifest["input_membership"][name]
    if task in {i for role in manifest["input_membership"]["source"].values() for i in role}:
        raise ValueError("Spreadsheet audit membership overlaps native evolution")
    snapshots = _read(trust / "selection.json")["snapshots"]
    schedule = AuditSchedule(**manifest["audit_schedule"])
    checkpoints = {int(role[11:]): value for role, value in snapshots.items() if role.startswith("checkpoint-")}
    roles = [
        (role, repetition, snapshot["id"], f"{name}-{role}" + (f"-rep{repetition}" if repetition > 1 else ""))
        for role, total, snapshot in execution_plan(schedule, snapshots["initial"], snapshots["selected"], checkpoints)
        for repetition in range(1, total + 1)
    ]
    completed = {p.stem for p in trust.glob(f"{name}-*.json")}
    if not 0 < len(completed) < len(roles) or completed != {r[-1] for r in roles[:len(completed)]}:
        raise ValueError("Spreadsheet audit arms must form a completed prefix")
    provider = run / "provider-chat"
    failures = [call for call in ledger_status(provider)["calls"] if call["state"] != "success"]
    interruption = None
    rejected = None
    if failures:
        (rejected,) = failures
        interruption = verified_http_interruption(provider / "deepseek-debug.sqlite3", rejected["call_id"], _CHAT)
        allowed = (interruption["http_status"] == 503
                   or profile == ("opro", "hermes") and interruption["http_status"] == 429)
        if not allowed:
            raise ValueError("Only a settled service interruption can resume this workbook")
        all_calls = tuple(settled(run, "chat", _CHAT, witnessed_rejection=rejected["call_id"],
                                 rejected_state="http_error"))
    else:
        all_calls = tuple(settled(run, "chat", _CHAT))
    if interruption is None and not turn_limit and len(all_calls) != manifest["budget"]["requests"]:
        raise ValueError("Original Spreadsheet run did not reach its request limit")
    benchmark = create_benchmark(audit["benchmark"])
    verifier = spreadsheet_witnesses(run, benchmark, config)
    (native_task,) = benchmark.test
    if native_task.task_id != task:
        raise ValueError("Spreadsheet holdout task differs from the native benchmark")
    entries = []
    for role, rep, snapshot, stem in roles[:len(completed)]:
        archive = trust / f"{stem}.json"
        key = (name, role, rep)
        if previous is not None and key in previous["cached"]:
            inherited = Path(previous["source"]) / "trust" / archive.name
            entries.append(_inherited_execution(previous_manifests,name,archive,inherited))
            continue
        (row,) = _read(archive)
        files, inputs, process, doc = _snapshot_invocation(run, stem, snapshot)
        added, count, _ = verifier(row, snapshot)
        carried = ()
        if previous is not None and stem == previous["spreadsheet_audit_tail"].role:
            carried = tuple(previous["spreadsheet_audit_tail"].replies)
        _matching_calls(all_calls, files[0].parent.name, process["inference_calls"], carried=carried)
        if (row["task"]["task_id"] != task or row["messages"][0]["snapshot_id"] != snapshot
                or any(row[key] != doc[key] for key in ("status", "output", "usage", "error_message"))
                or doc["status"] != "finished" or process["wire_errors"]
                or row["messages"][1:-count] != doc["messages"]
                or inputs.get("original_prompt", inputs["prompt"])
                != row["task"]["question"].split("\n\nSpreadsheetBench2 task environment:", 1)[0]):
            raise ValueError("Saved Spreadsheet arm differs from the native execution")
        entries.append({"role": role, "repetition": rep, "snapshot_id": snapshot, "evidence": archive.name,
                        "sha256": digest(archive), "reused": False,
                        "witnesses": [{"file": str(path.relative_to(run)), "sha256": digest(path)}
                                      for path in (*files, *added)]})
    _, _, snapshot, stem = roles[len(completed)]
    files, inputs, process, doc = _snapshot_invocation(run, stem, snapshot)
    count = process["inference_calls"]
    tail = _matching_calls(all_calls, files[0].parent.name,
                           count if turn_limit and interruption is None else count - 1)
    if interruption is not None and rejected["call_id"] != f"{files[0].parent.name}-{count:04d}":
        raise ValueError("The concurrency rejection does not belong to the next missing workbook arm")
    (failed_episode,) = (
        (p, row) for p in (run / "environment-spreadsheetbench2").glob("*.json")
        if (row := _read(p))["status"] == "failed" and row["task_id"] == task
    )
    failure_path, failure = failed_episode
    error_type = "TransportError" if interruption is not None else "BudgetExceeded"
    wire_errors = ([] if turn_limit and interruption is None
                   else [{"error_type": error_type, "calls": count}])
    if (doc["status"] != "error" or process["wire_errors"] != wire_errors
            or inputs["environment"]["task_id"] != task or failure["phase"] != "harness"
            or failure["submission"] is not None
            or failure["task_checksum"] != inputs["environment"]["task_checksum"]
            or failure["task_checksum"] != native_task.metadata["task_checksum"]):
        raise ValueError("Spreadsheet continuation differs from the witnessed tool episode")
    edited = verify_workbook_observations(Path(native_task.env) / "environment/input.xlsx", failure["tools"])
    if interruption is not None and state["error"] != f"Native trajectory failed: {doc['error_message']}":
        raise ValueError("Spreadsheet provider interruption differs from the terminal run state")
    if turn_limit and interruption is None:
        if (state["error"] != "Native trajectory failed: Pi reached max_turns"
                or doc["error_message"] != "Pi reached max_turns"
                or count != manifest["target"]["max_turns"] or count != inputs["config"]["max_turns"]
                or not edited or stem != f"{name}-selected"
                or len(completed) != 2 or manifest["formal_data_used"]):
            raise ValueError("Expected the Pi workbook already edited at its native turn limit")
        tail = SpreadsheetPiCompletionTail(files, stem, tail)
    else:
        tail = SpreadsheetAuditTail(manifest["harness"], files, stem, tail)
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "spreadsheet-budget",
        "source": str(run), "manifest_sha256": digest(run / "manifest.json"), "model_calls": 0,
        "audits": {name: {"task_ids": [task], "executions": entries}},
        "spreadsheet_audit_tail": {
            "role": stem, "invocation_sha256": digest(files[0]), "episode_sha256": digest(failure_path),
            "settled_requests": len(tail.replies),
        },
        **({"discarded": {"provider": "provider-chat", "call_id": rejected["call_id"], "state": "http_error"},
            "provider_interruption": interruption} if interruption is not None else {}),
    }, tail
