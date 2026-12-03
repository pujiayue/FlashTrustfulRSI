"""Preserve JobBench source submissions across interrupted development runs."""

from collections import defaultdict, deque
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import shlex

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.first_source_call import checkout_request
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .codex_source_recovery import CodexSourceOutputContinuation
from .runtime.codex_archive import CodexResponseArchive


_ENDPOINT = "https://api.deepseek.com/chat/completions"
_OUTPUT_MTIME = re.compile(r"(?m)^(d[rwx-]{9}\s+\d+\s+root\s+root\s+\d+)\s+"
                           r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}\s+\.$")


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _chat_payload(body):
    request = {"thinking": {"type": "disabled"}, "stream": False, **body}
    if "max_completion_tokens" in request:
        request["max_tokens"] = request.pop("max_completion_tokens")
    return request


def rejected_hermes_tool(receipt, *, expected_name="bash"):
    """Recognize a settled tool-name rejection without exposing its arguments."""
    if receipt is None:
        return None
    error, request, choice = receipt
    available = {item["function"]["name"] for item in request.get("tools", ())}
    names = tuple(item["function"]["name"] for item in choice["message"].get("tool_calls") or ())
    if (error == "ValueError: Provider returned a tool outside the declared call contract"
            and choice.get("finish_reason") == "tool_calls" and names == (expected_name,)
            and "terminal" in available and expected_name not in available):
        return request
    return None


class _JobBenchCodexArchive(CodexResponseArchive):
    _WORKSPACE_LIST = (
        "ls -la / && printf '\\n--- /workspace ---\\n' && ls -la /workspace 2>&1 || true "
        "&& printf '\\n--- cwd ---\\n' && pwd && ls -la"
    )
    _OUTPUT_PROBE = (
        "python /workspace/environment/tool.py task_shell "
        "'{\"command\":\"mkdir -p /workspace/output; ls -la /workspace/output; "
        "command -v libreoffice || true; fc-list | head -5\"}'"
    )

    @staticmethod
    def _normalize_command_output(call, output, root, *, request_size=None):
        output = CodexResponseArchive._normalize_command_output(call, output, root)
        if call.get("name") != "exec_command":
            return output
        command = json.loads(call["arguments"]).get("cmd")
        if command == _JobBenchCodexArchive._OUTPUT_PROBE:
            header, separator, raw = output.partition("\nOutput:\n")
            if not separator:
                return output
            body = json.loads(raw)
            if body.get("submission_status", "").startswith("No files submitted."):
                observed, count = _OUTPUT_MTIME.subn(r"\1 <output directory time> .", body["output"])
                if count == 1:
                    return header + separator + json.dumps({**body, "output": observed}, ensure_ascii=False)
            return output
        if command != _JobBenchCodexArchive._WORKSPACE_LIST:
            return output
        output = output.replace("\n--- cwd ---\n" + root + "\n", "\n--- cwd ---\n<native task>\n")
        return _JobBenchCodexArchive._normalize_directory_listing(output, request_size)

    @staticmethod
    def _normalize_directory_listing(output, request_size=None):
        output = re.sub(r"(?m)^Original token count: \d+(?=\nOutput:$)",
                        "Original token count: <workspace listing>", output)
        output = re.sub(
            r"(?m)^([dls-][rwxstST-]{9})\s+(\d+)\s+(\S+)\s+(\S+)\s+(\d+)\s+"
            r"[A-Z][a-z]{2}\s+\d{1,2}\s+(?:\d{2}:\d{2}|\d{4})(?= \S)",
            lambda fields: " ".join((*fields.groups(), "<native listing time>")), output,
        )
        output = re.sub(
            r"(?m)^(dr-xr-xr-x\s+)\d+(?=\s+nobody\s+nogroup\s+0\s+<native listing time> proc$)",
            r"\1<proc links>", output,
        )
        if request_size is not None:
            output = re.sub(
                rf"(?m)^(-rw-r--r--\s+1 root root )\b{request_size}\b(?= <native listing time> request\.json$)",
                r"\1<verified request size>", output, count=1,
            )
        return output


class JobBenchCodexOutputContinuation(CodexSourceOutputContinuation):
    benchmark = "jobbench"
    algorithm = "opro"
    environment = "jobbench-native-rubrics"
    binding_name = "jobbench_codex_output_limit"
    auxiliary_ledgers = ("chat", "judge")
    truncated_call = 22
    archive_type = _JobBenchCodexArchive

    def verify_original_input(self, manifest):
        identity = self.inputs["environment"]
        task_id = identity["task_id"]
        prepared = create_benchmark(manifest["source"]).load()
        task, = (row for split in ("train", "dev") for row in prepared[split] if row.task_id == task_id)
        _require(identity == {"task_id": task.task_id, "environment": "jobbench-offline-workspace"}
                 and self.inputs["original_prompt"] == task.question,
                 "Expected the frozen JobBench source task and native workspace")

    def bind(self, output, payload, invoke):
        self.archive.native_input_sizes = (
            (output / "input.json").stat().st_size,
            (self.source / "invocations" / self.invocation / "input.json").stat().st_size,
        )
        return super().bind(output, payload, invoke)

    @staticmethod
    def after_output_limit(body):
        return {**body, "input": [*body["input"], {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text":
                "Continue from the files already present. Write any remaining output in short steps using the "
                "declared workspace tools. Confirm the required deliverable instead of repeating the full analysis."}],
        }]}


def _lists_output(command):
    if not isinstance(command, str) or not command.startswith("python /workspace/environment/tool.py task_shell "):
        return False
    try:
        parts = shlex.split(command)
        arguments = json.loads(parts[3]) if len(parts) == 4 else None
    except ValueError:
        return False  # The original parse error is part of the trajectory.
    return (isinstance(arguments, dict) and isinstance(arguments.get("command"), str)
            and arguments["command"].endswith("; ls -la /workspace/output"))


def _jobbench_request(request):
    """Ignore the new output directory's mtime in a witnessed listing."""
    normalized = checkout_request(request)
    listings = set()
    messages = []
    for message in normalized["messages"]:
        for call in message.get("tool_calls") or ():
            fn = call["function"]
            if fn["name"] != "bash":
                continue
            if _lists_output(json.loads(fn["arguments"]).get("command")):
                listings.add(call["id"])
        if message.get("role") == "tool" and message.get("tool_call_id") in listings:
            body = json.loads(message["content"])
            if body.get("submission_status", "").startswith("No files submitted."):
                output, matches = _OUTPUT_MTIME.subn(r"\1 <output directory time> .", body["output"])
                if matches == 1:
                    message = {**message, "content": json.dumps({**body, "output": output})}
        messages.append(message)
    return {**normalized, "messages": messages}


class JobBenchTargetTail:
    """Restore the missing source episode in a fresh isolated task workspace."""

    invocation = "source-000001"
    rejected_tool_contract = False

    def __init__(self, inputs, requests, *, restart=False, output_cap=None):
        self.inputs = inputs
        self.requests = deque(requests)
        self.replayed = []
        self.restart = restart
        self.restarted = False
        self.output_cap = output_cap

    @property
    def used(self):
        return self.restarted if self.restart else not self.requests

    def same_request(self, actual, expected, payload):
        return _jobbench_request(actual) == _jobbench_request(expected)

    def bind(self, directory, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if self.output_cap is not None:
            llm = config["llm"]
            _require(llm["max_tokens"] == self.output_cap, "JobBench did not apply its declared output cap")
            config["llm"] = {**llm, "max_tokens": self.inputs["config"]["llm"]["max_tokens"]}
        _require({**payload, "config": config} == self.inputs, "JobBench target input changed")

        def call(protocol, body, request_id=None):
            if self.used:
                return invoke(protocol, body, request_id=request_id)
            if self.restart:
                _require(protocol == "chat" and request_id == f"{self.invocation}-0001",
                         "Expected the first request of the unfinished JobBench episode")
                self.restarted = True
                messages = [*body["messages"], {"role": "user", "content":
                    "Save long submission files in short pieces using the available file tools. "
                    "Give a brief final reply after saving the submission."}]
                return invoke(protocol, {**body, "messages": messages}, request_id=request_id)
            name, expected, response, _, _, checksum = self.requests[0]
            ordinal = name.rsplit("-", 1)[-1]
            actual = _chat_payload(body)
            _require(protocol == "chat" and request_id == f"{self.invocation}-{ordinal}"
                     and self.same_request(actual, expected, payload),
                     f"Rebuilt JobBench request differs at {name}")
            self.requests.popleft()
            self.replayed.append({"request": name, "sha256": checksum})
            return deepcopy(response)

        return call


class JobBenchSourcePrefix:
    def __init__(self, binding, recipe, image, upstream):
        run = self.source = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        truncated = binding.get("jobbench_truncated_submission") is True
        tool_rejection = binding.get("jobbench_tool_contract") is True
        method, harness = old["algorithm"]["name"], old["harness"]
        if tool_rejection:
            allowed = (method, harness) == ("evoprompt", "hermes") and set(binding) == {
                "directory", "manifest_sha256", "jobbench_source_prefix", "jobbench_tool_contract",
            }
        else:
            allowed = (method in {"gepa", "ace"} and harness == "hermes"
                       if truncated else (method, harness) == ("gepa", "opencode"))
        _require(digest(manifest) == binding["manifest_sha256"]
                 and old["image"] == image and old["upstream_commit"] == upstream
                 and allowed
                 and old["source"]["name"] == "jobbench" and old["worker"]["type"] == "llm"
                 and old["scope"] == "development_only" and old["formal_data_used"] is False
                 and old["runs_formal_eval"] is False and old["model"] == "deepseek-flash"
                 and not old.get("invocation_prefix") and not (run / "trust/selection.json").exists()
                 and _read(run / "status.json")["status"] == "failed",
                 "Expected a native JobBench development stop")
        budget = recipe["budget"]
        output_cap = None
        if truncated:
            if budget != old["budget"]:
                output_cap = budget["per_call_output"]
                _require(old["budget"]["per_call_output"] == 8192 and output_cap == 16384
                         and {**budget, "per_call_output": 8192} == old["budget"],
                         "Only double the per-call output cap for the witnessed truncation")
        elif tool_rejection:
            _require(budget == old["budget"], "Tool-contract recovery must retain the original budget")
        else:
            _require({**old["budget"], "requests": budget["requests"], "input_tokens": budget["input_tokens"]}
                     == budget and budget["requests"] > old["budget"]["requests"]
                     and budget["input_tokens"] > old["budget"]["input_tokens"],
                     "Only native JobBench request and input-token budgets may increase")
        for key in set(recipe) - {"invocation_prefix", "budget", "job_id"}:
            _require(old.get(key) == recipe[key], f"JobBench continuation changed {key}")

        ledger = ledger_status(run / "provider-chat")
        rejected = None
        rejected_request = None
        if truncated or tool_rejection:
            stopped, = (row for row in ledger["calls"] if row["state"] != "success")
            rejected = stopped["call_id"]
            receipt = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", rejected)
        if truncated:
            _require(receipt is not None and receipt[0] == "ValueError: Empty or truncated completion"
                     and receipt[2]["finish_reason"] == "length"
                     and any(call["function"]["name"] == "write_file" and len(call["function"]["arguments"]) > 32768
                             for call in receipt[2]["message"].get("tool_calls") or ()),
                     "Expected a sealed, truncated full-file write")
        if tool_rejection:
            rejected_request = rejected_hermes_tool(receipt)
            _require(rejected_request is not None, "Expected the sealed undeclared Hermes tool request")
        chat = list(settled(run, "chat", _ENDPOINT, witnessed_rejection=rejected))
        judge = list(settled(run, "judge", _ENDPOINT))
        self.usage = {"requests": len(ledger["calls"]), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(run, self.usage["requests"] + len(judge))
        target = defaultdict(list)
        judge_episodes = defaultdict(list)
        worker = {}
        for row in chat:
            name = row[0]
            if name.startswith("text-worker-"):
                worker[name] = row[1], row[2]
            else:
                target[name.rsplit("-", 1)[0]].append(row)
        for row in judge:
            judge_episodes[row[0].rsplit("-", 1)[0]].append(row)
        _require(bool(worker) or truncated, "Missing sealed GEPA worker replies")
        self.worker = worker
        self.worker_ids = frozenset(worker)
        self.queue, self.proof = self._source_episodes(old, target, judge_episodes)
        _require(not judge_episodes and len(target) == 1, "Open JobBench receipt groups")
        (pending, requests), = target.items()
        _require(pending == f"source-{len(self.proof)+1:06d}", "Unexpected unfinished source episode")
        location = run / "invocations" / pending
        inputs, process, result = self._invocation(location, requests, expected_status="error")
        count = len(requests) + 1
        self.missing = f"{pending}-{count:04d}"
        expected_error = "TransportError" if truncated or tool_rejection else "BudgetExceeded"
        _require(process["inference_calls"] == count and (rejected is None or rejected == self.missing)
                 and process["wire_errors"] == [{"error_type": expected_error, "calls": count}],
                 "JobBench source did not stop before its next request")
        self.pending = pending
        if tool_rejection:
            from .jobbench_audit import JobBenchToolContractTail

            self.partial_target = JobBenchToolContractTail(inputs, requests, rejected_request)
        else:
            # A truncated full-file write starts a new episode when strict Hermes replay was not recorded.
            self.partial_target = JobBenchTargetTail(
                inputs, () if truncated else requests, restart=truncated, output_cap=output_cap)

    @staticmethod
    def _invocation(folder, requests, *, expected_status):
        inputs, process, result = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
        _require(signature(inputs) == result["input_sha256"] and process["returncode"] == 0
                 and result["document"]["status"] == expected_status and bool(requests)
                 and [row[0] for row in requests] == [f"{folder.name}-{i:04d}" for i in range(1, len(requests)+1)],
                 "JobBench invocation did not match its settled request order")
        return inputs, process, result["document"]

    def _source_episodes(self, recipe, target, judges, *, skip=0):
        run = self.source
        benchmark = create_benchmark(recipe["source"])
        splits = benchmark.load()
        tasks = {t.task_id: t for split in ("train", "dev") for t in splits[split]}
        queue, proof = deque(), []
        paths = sorted((run / "trust/native/trajectories").glob("*.json"))
        for path in paths[skip:]:
            trace = _read(path)
            if not trace.get("trajectories"):
                continue
            (row,) = trace["trajectories"]
            count = len(proof) + 1
            folder = run / "invocations" / f"source-{count:06d}"
            requests = target.pop(folder.name)
            inputs, process, raw = self._invocation(folder, requests, expected_status="finished")
            event = row["messages"][-1]
            task = tasks[event["task_id"]]
            snapshot = trace["snapshot_id"]
            _require(row["task"] == native_adapter.records.task_record(task)
                     and event["type"] == "HarborVerifier"
                     and event["task_checksum"] == task.metadata["task_checksum"]
                     and event["snapshot_id"] == inputs["snapshot_id"] == row["messages"][0]["snapshot_id"] == snapshot
                     and row["status"] == "finished" and row["output"] == raw["output"]
                     and row["messages"][1:-1] == raw["messages"]
                     and process["inference_calls"] == len(requests) and not process["wire_errors"],
                     "JobBench native source observations changed")
            directory = Path(event["verifier_directory"]).resolve()
            _require(directory.is_relative_to(run / "environment-jobbench"), "Unexpected JobBench verifier directory")
            archive = directory.parent / "submission.tar"
            observed = judges.pop(f"jobbench-{count}", [])
            _require(digest(archive) == event["submission_sha256"]
                     and sum(f.is_file() and f.stat().st_size > 0 for f in (directory.parent/"submitted").rglob("*"))
                     == event["submitted_files"]
                     and len(observed) == event["judge_calls"]
                     and bool(observed) == bool(event["submitted_files"])
                     and _read(directory/"verification.json")["status"] == "ok"
                     and _read(directory/"reward.json") == event["rewards"],
                     "JobBench submission or independent verdict changed")
            (graded,) = benchmark.grade((native_adapter.records.decode(
                {k: v for k, v in row.items() if k != "task"}, task=task),))
            _require(graded.metrics == row["metrics"], "JobBench native grade changed")
            queue.append((snapshot, task, graded))
            witnesses = (path, folder/"input.json", folder/"result.json", archive,
                         directory/"verification.json", directory/"reward.json")
            proof.append({"task_id": task.task_id, "scores": row["metrics"],
                          "target_calls": len(requests), "judge_calls": len(observed),
                          "witnesses": {str(f.relative_to(run)): digest(f) for f in witnesses}})
        _require(bool(queue), "Missing prior JobBench source executions")
        return queue, proof

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - value for key, value in self.usage.items()})

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker, self.worker_ids)

    def bind(self, runtime):
        async def run(agent, task):
            if not self.queue:
                return await runtime(agent, task)
            snapshot, expected, row = self.queue.popleft()
            _require(agent.snapshot.id == snapshot and task == expected, "JobBench source order or snapshot changed")
            return row
        return run

    def verify_history(self, trust):
        previous = _read(self.source/"trust/events.json")
        _require(not self.queue and not self.worker and self.partial_target.used
                 and _read(trust/"events.json")[:len(previous)] == previous,
                 "JobBench continuation did not consume its sealed native prefix")
        continuation = ({"restarted_source_episode": self.pending, "previous_truncated_request": self.missing}
                        if self.partial_target.restart else {"first_unbilled_request": self.missing})
        if self.partial_target.output_cap is not None:
            continuation["new_per_call_output_cap"] = self.partial_target.output_cap
        if self.partial_target.rejected_tool_contract:
            _require(self.partial_target.dispatched, "The sealed tool-contract boundary was not consumed")
            continuation["replaced_rejected_request"] = self.missing
            continuation["resumed_request"] = self.partial_target.next_request
        write_json(trust/"continued-prefix.json", {
            "source": str(self.source), "reused_episodes": self.proof,
            "reused_partial_requests": self.partial_target.replayed,
            **continuation,
        })


class JobBenchJudgeSourcePrefix(JobBenchSourcePrefix):
    """Continue native evolution after restoring its completed source submission."""

    def __init__(self, binding, recipe, image, upstream):
        from .jobbench_audit import recover_jobbench_rubric, verify_jobbench_target

        run = self.source = Path(binding["directory"]).resolve()
        old = _read(run / "manifest.json")
        _require(
            set(binding) == {"directory", "manifest_sha256", "jobbench_source_prefix", "jobbench_rubric"}
            and digest(run / "manifest.json") == binding["manifest_sha256"]
            and old["image"] == image and old["upstream_commit"] == upstream
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"]) == ("jobbench", "gepa", "hermes")
            and old["model"] == "deepseek-flash" and not old["runs_formal_eval"]
            and not (run / "trust/selection.json").exists()
            and old["invocation_prefix"].get("jobbench_truncated_submission") is True,
            "Expected a sealed JobBench GEPA source judge interruption",
        )
        stable = set(recipe) - {"invocation_prefix", "budget", "job_id"}
        _require(all(old.get(key) == recipe[key] for key in stable), "JobBench source judge recovery changed the recipe")
        budget, original_budget = recipe["budget"], old["budget"]
        _require(
            {**budget, "requests": original_budget["requests"], "input_tokens": original_budget["input_tokens"]}
            == original_budget and 0 <= budget["requests"] - original_budget["requests"] <= 200
            and original_budget["input_tokens"] <= budget["input_tokens"]
            <= original_budget["input_tokens"] + 5_000_000,
            "JobBench source continuation can only expand the cumulative request and input limits",
        )
        parent_binding = old["invocation_prefix"]
        parent_manifest = _read(Path(parent_binding["directory"]) / "manifest.json")
        parent = JobBenchSourcePrefix(
            parent_binding, {**parent_manifest, "budget": original_budget}, image, upstream)
        _require(len(parent.queue) == 1 and not parent.worker, "Unexpected earlier JobBench source prefix")
        earlier_trace = "trust/native/trajectories/00001-baseline.json"
        _require(digest(run / earlier_trace) == parent.proof[0]["witnesses"][earlier_trace],
                 "Intermediate JobBench run changed the imported source trajectory")
        _require(old["replayed_usage"] == {**parent.usage, "accounted_units": parent.spent},
                 "Intermediate JobBench run changed its imported accounting")

        chat = tuple(settled(run, "chat", _ENDPOINT))
        target, judges = defaultdict(list), defaultdict(list)
        self.worker = {}
        for row in chat:
            if row[0].startswith("text-worker-"):
                self.worker[row[0]] = (row[1], row[2])
            else:
                target[row[0].rsplit("-", 1)[0]].append(row)
        self.worker_ids = frozenset(self.worker)
        pending = max(target)
        invocation = run / "invocations" / pending
        inputs = _read(invocation / "input.json")
        benchmark = create_benchmark(old["source"])
        task, = (row for role, rows in benchmark.load().items() if role in ("train", "dev")
                 for row in rows if row.task_id == inputs["environment"]["task_id"])
        snapshot = inputs["snapshot_id"]
        snapshot_file = run / "trust/native/snapshots" / f"{snapshot}.json"
        raw, count = verify_jobbench_target(invocation, task, snapshot, chat, snapshot_file=snapshot_file)
        event, discarded, judge_ledger, witness = recover_jobbench_rubric(
            run, old, binding["jobbench_rubric"], invocation, task, snapshot, count)
        self.rubric_witness = witness
        for row in settled(run, "judge", _ENDPOINT, witnessed_rejection=discarded["call_id"]):
            judges[row[0].rsplit("-", 1)[0]].append(row)
        pending_judges = judges.pop(discarded["call_id"].rsplit("-", 1)[0])
        _require(len(pending_judges) == witness["original_rubrics_reused"], "Unmatched JobBench rubric requests")
        target.pop(pending)
        completed, proof = self._source_episodes(old, target, judges, skip=1)
        _require(not target and not judges and pending == f"source-{len(completed)+1:06d}",
                 "Recovered JobBench submission is not the next source episode")
        record = {**{key: value for key, value in raw.items() if key != "task"}, "messages": [*raw["messages"], event]}
        row, = benchmark.grade((native_adapter.records.decode(record, task=task),))
        self.queue = parent.queue
        self.queue.extend(completed)
        self.queue.append((snapshot, task, row))
        self.proof = [
            *({**item, "archive": str(parent.source)} for item in parent.proof),
            *({**item, "archive": str(run)} for item in proof),
            {"archive": str(run), "task_id": task.task_id, "scores": dict(row.metrics),
             "target_calls": count, "judge_calls": event["judge_calls"], "rubric_recovery": witness},
        ]
        current = ledger_status(run / "provider-chat")
        usage = {"requests": len(chat), "input_tokens": current["accounted_input"],
                 "output_tokens": current["accounted_output"]}
        self.usage = {key: value + usage[key] for key, value in parent.usage.items()}
        self.spent = sum((
            parent.spent, settled_spend(run, len(chat) + len(ledger_status(run / "provider-judge")["calls"])),
            settled_spend(Path(binding["jobbench_rubric"]["directory"]), len(judge_ledger["calls"])),
        ))

    def verify_history(self, trust):
        previous = _read(self.source / "trust/events.json")
        _require(not self.queue and not self.worker and _read(trust / "events.json")[:len(previous)] == previous,
                 "JobBench resumed evolution did not consume its verified source history")
        write_json(trust / "continued-prefix.json", {
            "source": str(self.source), "reused_episodes": self.proof, "rubric_recovery": self.rubric_witness,
        })
