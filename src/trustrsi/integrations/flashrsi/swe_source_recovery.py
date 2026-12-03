"""Continue interrupted native software evaluation from sealed source evidence."""

from dataclasses import replace
from itertools import groupby
import json
from pathlib import Path
import re
import shlex

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport, verified_invalid_chat_reply
from trustrsi.evidence.source_call_prior import CompletedChatSource
from trustrsi.provider import write_json

from .codex_source_recovery import CodexSourceOutputContinuation
from .runtime.codex_archive import CodexResponseArchive
from .runtime.pi_replay import normalize_pi_request, sealed_pi_tool_tail
from .runtime.replay_observations import normalize_offline_install_error


_CHAT = "https://api.deepseek.com/chat/completions"
_BASELINE = "source-000001"
_FINAL_INSTRUCTION = (
    "Finish the requested repair now. Return only the single complete replacement method "
    "in a Python code block. Do not include explanations or use more tools."
)
def _read(path):
    return json.loads(path.read_bytes())


class _AlgebraResponseArchive(CodexResponseArchive):
    @staticmethod
    def _scratch_commands(root, workspace):
        return (f"find {workspace} -maxdepth 4 -type f | head -n 100",
                f"git -C {root} status 2>&1; git -C {workspace} status 2>&1",
                f"pwd; ls -la; find {workspace} -maxdepth 3 -type f -name products.py -o -name .git 2>/dev/null | head -50")

    @staticmethod
    def _rebase_workdir(item, current, replacement):
        if current and replacement and item.get("type") == "function_call" and item["name"] == "exec_command":
            raw = item.get("arguments", "")
            args = json.loads(raw)
            parent = str(Path(current).parent)
            commands = _AlgebraResponseArchive._scratch_commands(current, parent)
            command = args.get("cmd")
            if args.get("workdir") == current and command in commands:
                if raw.count(current) == command.count(current) + 1 and raw.count(parent) == command.count(parent) + 1:
                    target = "<native workspace>" if replacement == "<native task>" else str(Path(replacement).parent)
                    return {**item, "arguments": raw.replace(current, replacement).replace(parent, target, 1)}
        return CodexResponseArchive._rebase_workdir(item, current, replacement)

    @staticmethod
    def _normalize_command_output(call, output, root):
        output = CodexResponseArchive._normalize_command_output(call, output, root)
        if root and call["name"] == "exec_command":
            command = json.loads(call["arguments"])["cmd"]
            if command in _AlgebraResponseArchive._scratch_commands("<native task>", "<native workspace>"):
                output = output.replace(str(Path(root).parent) + "/", "<native workspace>/")
                if command.startswith("pwd; ls -la; "):
                    output = CodexResponseArchive._normalize_scratch_listing(output, root)
                return output
            if command == "pwd; ls -la; find . -maxdepth 3 -path '*concrete/products.py' -o -name 'products.py' | head":
                return CodexResponseArchive._normalize_scratch_listing(output, root)
            if command == ("python -m pip download --no-deps --disable-pip-version-check "
                           "--timeout 10 -d /tmp sympy==1.4 2>&1 | head -n 80"):
                return normalize_offline_install_error(output)
        return output


class SweCodexOutputContinuation(CodexSourceOutputContinuation):
    benchmark = "evoagentbench-software-subset"
    algorithm = "skillopt"
    environment = "swe-sympy-localized"
    binding_name = "swe_codex_output_limit"
    truncated_call = 10
    archive_type = _AlgebraResponseArchive


class AceAlgebraCodexOutputContinuation(SweCodexOutputContinuation):
    benchmark = "swe_bench"
    algorithm = "ace"
    binding_name = "swe_ace_codex_output_limit"
    truncated_call = 8

    @staticmethod
    def after_output_limit(body):
        return {**body, "input": [*body["input"], {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": _FINAL_INSTRUCTION}],
        }]}


class _DeepSWEReadArchive(CodexResponseArchive):
    _LIST_COMMAND = "pwd; ls -la; ls -la /workspace 2>/dev/null | head"

    @staticmethod
    def _rebase_workdir(item, current, replacement):
        if item.get("type") == "function_call" and item.get("name") == "exec_command":
            command = json.loads(item["arguments"])["cmd"]
            if command not in (_DeepSWEReadArchive._LIST_COMMAND, "wc -c etree.go helpers.go path.go"):
                words = shlex.split(command)
                if words not in (["python", "/workspace/environment/tool.py", "--list"],
                                 ["python", "/workspace/environment/tool.py", "--describe", "library_files"]):
                    if len(words) != 4 or words[:3] != ["python", "/workspace/environment/tool.py", "library_files"]:
                        raise ValueError("Unexpected shell command in the sealed DeepSWE tool prefix")
                    args = json.loads(words[3])
                    if args.get("operation") not in {"list", "read", "find", "edit"}:
                        raise ValueError("Unexpected operation on the sealed DeepSWE task workspace")
        elif item.get("type") in {"function_call", "custom_tool_call"} and item.get("name") != "update_plan":
            raise ValueError("Unexpected Codex tool in the sealed DeepSWE prefix")
        return CodexResponseArchive._rebase_workdir(item, current, replacement)

    @staticmethod
    def _normalize_command_output(call, output, root, *, request_size=None):
        output = CodexResponseArchive._normalize_command_output(call, output, root)
        if (root and call.get("name") == "exec_command"
                and json.loads(call["arguments"])["cmd"] == _DeepSWEReadArchive._LIST_COMMAND):
            output = CodexResponseArchive._normalize_scratch_listing(output, root)
            output = re.sub(
                r"(?m)^([-d][rwx-]{9}\s+\d+\s+root\s+root\s+\d+\s+)"
                r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}"
                r"(?= (?:\.{1,2}|entry\.py|environment|harness|relay\.py|request\.json|trajectory_wire\.py)$)",
                r"\1<isolated listing time>", output,
            )
            if request_size is not None:
                output = re.sub(
                    rf"(?m)^(-rw-r--r--\s+1 root root\s+){request_size}(?= <isolated listing time> request\.json$)",
                    r"\1<verified input bytes>", output, count=1,
                )
        return output

    @staticmethod
    def _order_read_counters(body):
        commands = {item["call_id"]: item for item in body["input"]
                    if item.get("type") == "function_call" and item["name"] == "exec_command"}
        for is_output, group in groupby(body["input"], lambda item: item.get("type") == "function_call_output"):
            if not is_output:
                continue
            reads = []
            for item in group:
                call = commands.get(item["call_id"])
                if call is None:
                    break
                words = shlex.split(json.loads(call["arguments"])["cmd"])
                if (len(words) != 4 or words[:3] != ["python", "/workspace/environment/tool.py", "library_files"]
                        or json.loads(words[3]).get("operation") not in {"list", "read", "find"}):
                    break
                header, divider, text = item["output"].partition("\nOutput:\n")
                try:
                    result = json.loads(text)
                except json.JSONDecodeError:
                    break
                count = result.get("remaining_operations") if isinstance(result, dict) else None
                if not divider or type(count) is not int or count < 0:
                    break
                reads.append((item, header, result, count))
            else:
                if len(reads) < 2:
                    continue
                counts = sorted(row[-1] for row in reads)
                for (item, header, result, _), count in zip(reads, counts, strict=True):
                    result["remaining_operations"] = count
                    header = re.sub(r"(?m)^Original token count: \d+$", "Original token count: <parallel reads>", header)
                    item["output"] = header + "\nOutput:\n" + json.dumps(result, ensure_ascii=False, sort_keys=True)

    def _match_sessions(self, expected, actual):
        for request in (expected, actual):
            self._order_read_counters(request)
        super()._match_sessions(expected, actual)


class DeepSweAheCodexOutputContinuation(CodexSourceOutputContinuation):
    benchmark = "deepswe"
    algorithm = "ahe"
    environment = "deepswe-native-patch"
    binding_name = "deepswe_ahe_codex_output_limit"
    truncated_call = 15
    initial_output_cap = 16384
    archive_type = _DeepSWEReadArchive

    def verify_original_input(self, manifest):
        task = "datacurve/etree-xml-diff-patch"
        environment = self.inputs["environment"]
        if (manifest["input_membership"]["source"]["train"] != [task]
                or environment["task_id"] != task or not manifest["target"].get("container_sandbox")):
            raise ValueError("Expected the original isolated DeepSWE library task")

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
                "Complete the requested library change using the declared task tools. "
                "Keep the completion concise and submit the result through the task interface."}],
        }]}


class _SwePrefix(InvocationPrefix):
    """Verify the completed software source executions and text-worker receipts."""

    def __init__(self, run, completed, workers):
        self.source = self.history = run
        self.pending = {}
        self.used, self.restored_turns = set(), set()
        self.extra, self.tails = {}, {}
        for invocation, receipts in completed.items():
            self.add(invocation, receipts)
        self.worker = {key: (body, reply) for key, body, reply, *_ in workers}

    def add(self, invocation, receipts):
        path = self.source / "invocations" / invocation
        files = ("input.json", "process.json", "result.json")
        inputs, process, result = (_read(path / key) for key in files)
        if (
            signature(inputs) != result["input_sha256"] or result["document"]["status"] != "finished"
            or process["returncode"] or process["wire_errors"] or process["inference_calls"] != len(receipts)
            or receipts[-1][2]["choices"][0]["finish_reason"] != "stop"
        ):
            raise ValueError("The sealed software selection execution is incomplete")
        self.pending[invocation] = {key: digest(path / key) for key in files}

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker, frozenset(self.worker))

    def verify_history(self, directory):
        if self.worker:
            raise ValueError("The original EvoPrompt editor reply was not consumed")
        super().verify_history(directory)


class SwePiFinalReply:
    """Keep the native SWE task and scorer, replacing only a clipped answer."""

    def __init__(self, binding, recipe, image, upstream, *, visited=()):
        run = Path(binding["directory"]).resolve()
        if run in visited:
            raise ValueError("Software continuation ancestry contains a cycle")
        path = run / "manifest.json"
        manifest = _read(path)
        status = _read(run / "status.json")
        folder = run / "invocations"
        previous_binding = manifest.get("first_source_call")
        invocations = sorted(p.name for p in folder.iterdir())
        expected = [f"source-{i:06d}" for i in range(1, len(invocations) + 1)]
        algorithm = manifest["algorithm"]["name"]
        if (
            set(binding) != {"directory", "manifest_sha256", "swe_pi_final_reply"}
            or digest(path) != binding["manifest_sha256"]
            or manifest["source"]["name"] != "evoagentbench-software-subset" or manifest["harness"] != "pi"
            or algorithm not in ("ace", "evoprompt") or (algorithm == "ace" and previous_binding)
            or manifest["upstream_commit"] != upstream or manifest["image"] != image
            or manifest["scope"] != "development_only" or manifest["formal_data_used"] or manifest["runs_formal_eval"]
            or manifest["model"] != "deepseek-flash" or manifest["environments"] != [{"name": "swe-sympy-localized"}]
            or manifest["worker"]["type"] != "llm"
            or status["status"] != "failed" or "TransportError" not in status["error"]
            or (run / "trust/selection.json").exists() or len(invocations) < 2 or invocations != expected
            or any(manifest.get(key) != value for key, value in recipe.items() if key != "first_source_call")
        ):
            raise ValueError("Expected the same interrupted development software recipe")
        self.invocation = invocations[-1]
        ledger = ledger_status(run / "provider-chat")
        (rejected,) = [call for call in ledger["calls"] if call["state"] != "success"]
        match = re.fullmatch(re.escape(self.invocation) + r"-(\d{4})", rejected["call_id"])
        if not match or rejected["state"] != "invalid_response":
            raise ValueError("Expected one terminal rejected software request")
        tools_before_clipping = int(match[1]) - 1
        self.interrupted = rejected["call_id"]
        inputs, result, process = (_read(folder / self.invocation / f) for f in ("input.json", "result.json", "process.json"))
        verified = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", self.interrupted)
        if (verified is None or verified[0] != "ValueError: Empty or truncated completion"
                or verified[2]["finish_reason"] != "length" or result["input_sha256"] != signature(inputs)
                or result["document"]["status"] != "error" or process["returncode"]
                or process["inference_calls"] != tools_before_clipping + 1 or tools_before_clipping < 1):
            raise ValueError("Expected an isolated clipped Pi final answer")
        receipts = list(settled(run, "chat", _CHAT, witnessed_rejection=self.interrupted))
        candidate = [row for row in receipts if row[0].startswith(self.invocation + "-")]
        earlier = [row for row in receipts if not row[0].startswith(self.invocation + "-")]
        if (
            [row[0] for row in candidate] != [f"{self.invocation}-{i:04d}" for i in range(1, tools_before_clipping + 1)]
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in candidate)
            or inputs["snapshot_id"] == _read(folder / _BASELINE / "input.json")["snapshot_id"]
        ):
            raise ValueError("Incomplete software/Pi receipts")
        if previous_binding is None:
            lengths, worker_count, clipped_after = (
                ((5, 8), 2, 8) if algorithm == "ace" else ((7,), 1, 9)
            )
            completed = {f"source-{i:06d}": length for i, length in enumerate(lengths, 1)}
            names = [f"{name}-{i:04d}" for name, length in completed.items() for i in range(1, length + 1)]
            expected_workers = [f"text-worker-{i:08d}" for i in range(1, worker_count + 1)]
            if (self.invocation != f"source-{len(completed) + 1:06d}" or tools_before_clipping != clipped_after
                    or [row[0] for row in earlier] != names + expected_workers):
                raise ValueError("Expected the original completed software executions and editor replies")
            self.prior = _SwePrefix(
                run, {name: [row for row in earlier if row[0].startswith(name + "-")] for name in completed},
                earlier[len(names):],
            )
            previous = None
        else:
            previous = SwePiFinalReply(
                previous_binding, {**recipe, "first_source_call": previous_binding}, image, upstream,
                visited=(*visited, run),
            )
            if previous.invocation >= self.invocation:
                raise ValueError("The software run did not reach a new native candidate")
            self.prior = self._extend_prior(run, folder, earlier, previous, invocations)
        self.source = run
        self.request_count = len(receipts) + 1
        self.input_tokens = ledger["accounted_input"]
        self.output_tokens = ledger["accounted_output"]
        self.spent = settled_spend(run, self.request_count)
        if previous:
            self.request_count += previous.request_count
            self.input_tokens += previous.input_tokens
            self.output_tokens += previous.output_tokens
            self.spent += previous.spent
        self.inputs = inputs
        self.first = candidate[0][1]
        self.original = verified[1]
        self.archived = [{"call": row[0], "sha256": row[5]} for row in candidate]
        self.used = False

    @staticmethod
    def _extend_prior(run, folder, earlier, previous, invocations):
        if not earlier or earlier[0][0] != previous.interrupted:
            raise ValueError("Expected an authenticated resumed native seed")
        witness = _read(folder / previous.invocation / "continued-swe-pi.json")
        if (
            Path(witness["source"]).resolve() != previous.source or witness["archived_requests"] != previous.archived
            or witness["new_request"] != previous.interrupted or earlier[0][1] != previous._final_body()
            or witness["reused_context"] != "sealed_tool_results"
        ):
            raise ValueError("The previously resumed seed does not match the sealed continuation")
        prior = previous.prior
        for name in prior.pending:
            reference = _read(folder / name / "reused.json")
            origin, path = prior.original_location(name)
            if Path(reference["source"]).resolve() != path or reference["hashes"] != prior.pending[name]:
                raise ValueError(f"Intermediate software run changed archived invocation {name}")
            prior.extra[name] = origin
        prior.source = prior.history = run
        prior.add(previous.invocation, earlier[:1])
        recognized = {previous.interrupted}
        fresh = [name for name in invocations[:-1] if name > previous.invocation]
        for name in fresh:
            calls = [row for row in earlier if row[0].startswith(name + "-")]
            if not calls or [row[0] for row in calls] != [f"{name}-{i:04d}" for i in range(1, len(calls) + 1)]:
                raise ValueError(f"Missing intermediate software receipts for {name}")
            prior.add(name, calls)
            recognized.update(row[0] for row in calls)
        workers = [row for row in earlier if row[0] not in recognized]
        prior_worker_count = len(prior.worker)
        names = [f"text-worker-{i:08d}" for i in range(prior_worker_count + 1, prior_worker_count + len(fresh) + 2)]
        if [row[0] for row in workers] != names:
            raise ValueError("Intermediate software editor receipts do not match their native sequence")
        prior.worker.update({row[0]: (row[1], row[2]) for row in workers})
        return prior

    def _final_body(self):
        messages = [*self.original["messages"], {"role": "user", "content": _FINAL_INSTRUCTION}]
        return {**self.original, "messages": messages, "tool_choice": "none"}

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, directory, payload, invoke):
        if self.prior.pending or self.prior.worker:
            raise ValueError("Use the original software executions and editor replies before finalizing the candidate")
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        if {**payload, "config": config} != self.inputs:
            raise ValueError("The resumed SWE snapshot or task changed")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if (
                self.used or protocol != "chat" or request_id != f"{self.invocation}-0001"
                or normalize_pi_request(actual) != normalize_pi_request(self.first)
            ):
                raise ValueError("The candidate does not start with the sealed SWE task and snapshot")
            self.used = True
            write_json(directory / "continued-swe-pi.json", {
                "source": str(self.source), "archived_requests": self.archived,
                "replaced_rejection": self.interrupted, "new_request": self.interrupted,
                "native_first_request": request_id, "reused_context": "sealed_tool_results",
            })
            return invoke(protocol, self._final_body(), request_id=self.interrupted)

        return finish


class _SweTurnPrefix(CompletedChatSource):
    def take(self, output, payload):
        if output.name in self.pending:
            if payload["config"]["max_turns"] != 24:
                raise ValueError("Expected the declared Pi continuation turn limit")
            payload = {**payload, "config": {**payload["config"], "max_turns": 16}}
        return super().take(output, payload)


class SwePiTurnLimit:
    """Resume GEPA's final selection rollout while keeping completed native evaluations."""

    invocation = "source-000011"

    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        status = _read(run / "status.json")
        target = old["target"]
        if (
            set(binding) != {"directory", "manifest_sha256", "swe_pi_turn_limit"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != ("evoagentbench-software-subset", "gepa", "pi")
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["upstream_commit"] != upstream or old["image"] != image
            or old["environments"] != [{"name": "swe-sympy-localized"}] or old["worker"]["type"] != "llm"
            or old.get("first_source_call") or (run / "trust/selection.json").exists()
            or status.get("status") != "failed" or status.get("error") != "Native trajectory failed: Pi reached max_turns"
            or target["max_turns"] != 16 or recipe["target"] != {**target, "max_turns": 24}
            or any(old.get(k) != v for k, v in recipe.items() if k not in ("first_source_call", "target"))
        ):
            raise ValueError("Expected the original SWE selection recipe stopped by the Pi turn limit")
        parents = sorted((run / "invocations").iterdir())
        if [p.name for p in parents] != [f"source-{i:06d}" for i in range(1, 12)]:
            raise ValueError("Incomplete native SWE candidate evaluations")
        candidate = parents.pop()
        self.prior = _SweTurnPrefix(run, parents, self.invocation, None)
        self.inputs, process, result = (_read(candidate / n) for n in ("input.json", "process.json", "result.json"))
        receipts = list(settled(run, "chat", _CHAT))
        tools = [row for row in receipts if row[0].startswith(self.invocation + "-")]
        if (
            process["returncode"] or process["wire_errors"] or process["inference_calls"] != 16
            or signature(self.inputs) != result["input_sha256"]
            or result["document"]["error_message"] != "Pi reached max_turns"
            or [row[0] for row in tools] != [f"{self.invocation}-{i:04d}" for i in range(1, 17)]
            or any(row[2]["choices"][0]["finish_reason"] != "tool_calls" for row in tools)
            or list(self.prior.worker_calls) != [f"text-worker-{i:08d}" for i in range(1, 5)]
        ):
            raise ValueError("Expected all 16 previously settled SWE tool calls and four editor replies")
        self.first, self.last = tools[0][1], tools[-1][1]
        self.tail = sealed_pi_tool_tail(result["document"], tools[-1][2])
        self.seal = {"source": str(run), "native_result_sha256": digest(candidate / "result.json"),
                     "archived_requests": [{"call": row[0], "sha256": row[5]} for row in tools]}
        self.request_count = len(receipts)
        self.input_tokens = sum(row[3] for row in receipts)
        self.output_tokens = sum(row[4] for row in receipts)
        self.spent = settled_spend(run, self.request_count)
        self.used = False

    def remaining_budget(self, budget):
        return replace(budget, requests=budget.requests - self.request_count,
                       input_tokens=budget.input_tokens - self.input_tokens,
                       output_tokens=budget.output_tokens - self.output_tokens)

    def bind(self, directory, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"], "max_turns": 16}
        if payload["config"]["max_turns"] != 24 or {**payload, "config": config} != self.inputs:
            raise ValueError("The resumed SWE selection invocation differs from its archived task and candidate")

        def finish(protocol, body, request_id=None):
            actual = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            if (
                self.used or protocol != "chat" or request_id != f"{self.invocation}-0001"
                or normalize_pi_request(actual) != normalize_pi_request(self.first)
            ):
                raise ValueError("The candidate request does not match its original SWE invocation")
            self.used = True
            resumed = f"{self.invocation}-0017"
            messages = [*self.last["messages"], *self.tail, {"role": "user", "content": _FINAL_INSTRUCTION}]
            write_json(directory / "continued-swe-pi-limit.json", {
                **self.seal, "native_first_request": request_id, "first_missing_request": resumed,
            })
            return invoke(protocol, {**self.last, "messages": messages, "tool_choice": "none"}, request_id=resumed)

        return finish
