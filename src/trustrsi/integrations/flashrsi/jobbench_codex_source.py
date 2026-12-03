"""Continue a clipped JobBench source episode without rerunning the graded baseline."""

from collections import defaultdict
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json

from .jobbench import JobBenchEnvironment
from .jobbench_source import (
    JobBenchCodexOutputContinuation,
    JobBenchSourcePrefix,
    _JobBenchCodexArchive,
    _read,
    _require,
)
from .runtime.responses import DeepSeekResponsesProvider

_CHAT = "https://api.deepseek.com/chat/completions"
_OLD_CAP = 16384
_NEW_CAP = 32768
_LIST_TASK = "ls -la /workspace; echo ---; ls -la /workspace/task_folder 2>&1; echo ---; pwd; ls -la"
_READ_INPUT = "ls -la /workspace/environment; echo ---; cat /workspace/entry.py; echo ---; cat /workspace/request.json"


class _JobBenchSecondSourceArchive(_JobBenchCodexArchive):
    def _normalize_command_output(self, call, output, root, *, request_size=None):
        output = super()._normalize_command_output(call, output, root, request_size=request_size)
        command = json.loads(call["arguments"]).get("cmd") if call.get("name") == "exec_command" else None
        if command == _LIST_TASK:
            output = output.replace(f"\n---\n{root}\n", "\n---\n<native task>\n", 1)
            return self._normalize_directory_listing(output, request_size)
        if command != _READ_INPUT:
            return output
        listing, marker, tail = output.partition("\n---\n")
        entrypoint, last_marker, raw = tail.rpartition("\n---\n")
        if not marker or not last_marker:
            return output
        observed, archive = self.native_inputs
        expected = archive if root == self.original_task_root else observed
        document = json.loads(raw)
        _require(document == expected, "Codex read a different native task input")
        config = {**document["config"], "source_dir": archive["config"]["source_dir"]}
        return (self._normalize_directory_listing(listing) + marker + entrypoint + last_marker
                + json.dumps({**document, "config": config}, sort_keys=True, ensure_ascii=False))


class _JobBenchSecondSourceTarget:
    invocation = "source-000001"

    def __init__(self, source, folder, archive, inputs):
        self.source, self.folder, self.archive, self.inputs = source, folder, archive, inputs

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def bind(self, output, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        _require(output.name == self.invocation and {**payload, "config": config} == self.inputs,
                 "Native JobBench second source task or candidate snapshot changed")
        self.archive.native_inputs = payload, self.inputs
        sizes = ((output / "input.json").stat().st_size, (self.folder / "input.json").stat().st_size)
        return self.archive.bind_transport(
            output, invoke, source=self.source, native_input_sizes=sizes, runtime_invocation=self.invocation,
            resume_request=JobBenchCodexOutputContinuation.after_output_limit,
        )


class JobBenchCodexSecondSourcePrefix(JobBenchSourcePrefix):
    """Reuse the original native grade and replay the failed source trajectory locally."""

    def __init__(self, binding, recipe, image, upstream):
        run = self.source = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = _read(manifest)
        state = _read(run / "status.json")
        _require(
            set(binding) == {"directory", "manifest_sha256", "jobbench_codex_second_source"}
            and digest(manifest) == binding["manifest_sha256"]
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"], old["worker"]["type"])
                == ("jobbench", "evoprompt", "codex", "llm")
            and (old["scope"], old["model"], old["formal_data_used"], old["runs_formal_eval"])
                == ("development_only", "deepseek-flash", False, False)
            and old["image"] == image and old["upstream_commit"] == upstream
            and old["target"].get("container_sandbox") is True
            and old["budget"]["per_call_output"] == _OLD_CAP
            and recipe["budget"] == {**old["budget"], "per_call_output": _NEW_CAP}
            and all(old.get(key) == value for key, value in recipe.items() if key not in ("invocation_prefix", "budget"))
            and not any(old.get(key) for key in ("invocation_prefix", "first_source_call", "resume_from"))
            and not (run / "trust/selection.json").exists()
            and state["status"] == "failed" and "TransportError" in state["error"],
            "Expected a sealed, unchanged JobBench second-source output limit",
        )
        first, stopped = sorted((run / "invocations").iterdir())
        _require((first.name, stopped.name) == ("source-000001", "source-000002"),
                 "Expected exactly one closed baseline and its interrupted candidate")
        self.rejected = f"{stopped.name}-0024"
        archive = _JobBenchSecondSourceArchive(run, stopped.name, _OLD_CAP, rejected_call=self.rejected,
                                               rejection="max_output_tokens")
        responses = tuple(settled(run, "responses", DeepSeekResponsesProvider.endpoint,
                                  witnessed_rejection=self.rejected))
        target = defaultdict(list)
        for response in responses:
            target[response[0].rsplit("-", 1)[0]].append(response)
        requests = target.pop(stopped.name)
        inputs, process, _ = self._invocation(stopped, requests, expected_status="error")
        _require(len(archive.entries) == 24 and len(requests) == 23 and process["inference_calls"] == 24
                 and process["wire_errors"] == [{"error_type": "TransportError", "calls": 24}]
                 and inputs["execution_boundary"]["network"] == "none",
                 "The native interruption does not match the rejected request")
        native = _read(first / "result.json")["document"]
        (answer,) = (item for item in target[first.name][-1][2]["output"] if item["type"] == "message")
        _require(answer["role"] == "assistant" and "".join(item["text"] for item in answer["content"]
                                                          if item["type"] == "output_text") == native["output"],
                 "The closed JobBench baseline differs from its final official answer")
        judges = defaultdict(list)
        for row in settled(run, "judge", _CHAT):
            judges[row[0].rsplit("-", 1)[0]].append(row)
        (config,) = old["environments"]
        _require(config["name"] == "jobbench-native-rubrics", "Expected the native JobBench environment")
        baseline = run / "trust/native/trajectories/00001-baseline.json"
        entry = _read(baseline)
        (record,) = entry["trajectories"]
        submission = JobBenchEnvironment.verify_submission(
            record, {"snapshot_id": entry["snapshot_id"], "role": "source", "repetition": 1}, run, config)
        _require(submission is not None and submission["status"] == "verified", "Missing sealed baseline rubric files")
        self.queue, self.proof = self._source_episodes(old, target, judges)
        _require(not target and not judges and len(self.queue) == 1, "Unexpected original target or judge receipts")
        (worker,) = settled(run, "chat", _CHAT)
        previous = _read(run / "trust/native/trajectories/00002-worker.json")
        _require(worker[0] == "text-worker-00000001" and worker[1]["messages"][-1]["content"] == previous["prompt"]
                 and worker[2]["choices"][0]["message"]["content"] == previous["trajectory"]["output"],
                 "Archived EvoPrompt worker answer differs from the native record")
        self.worker = {worker[0]: (worker[1], worker[2])}
        self.worker_ids = frozenset(self.worker)
        ledgers = [ledger_status(run / f"provider-{role}") for role in ("chat", "judge", "responses")]
        self.usage = {"requests": sum(len(l["calls"]) for l in ledgers),
                      "input_tokens": sum(l["accounted_input"] for l in ledgers),
                      "output_tokens": sum(l["accounted_output"] for l in ledgers)}
        self.spent = settled_spend(run, self.usage["requests"])
        self.partial_target = _JobBenchSecondSourceTarget(run, stopped, archive, inputs)

    def worker_transport(self, provider):
        sealed = super().worker_transport(provider)

        def invoke(protocol, body, request_id=None):
            if self.worker:
                _require(protocol == "chat" and body.get("max_tokens") == _NEW_CAP,
                         "Unexpected EvoPrompt output allowance")
                body = {**body, "max_tokens": _OLD_CAP}
            return sealed.invoke(protocol, body, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    def verify_history(self, trust):
        previous = _read(self.source / "trust/events.json")
        _require(not self.queue and not self.worker and self.partial_target.used
                 and _read(trust / "events.json")[:len(previous)] == previous,
                 "The original JobBench baseline or interrupted conversation was not fully reused")
        write_json(trust / "continued-prefix.json", {
            "source": str(self.source), "reused_episodes": self.proof, "retained_worker_requests": len(self.worker_ids),
            "replaced_truncated_request": self.rejected,
            "reused_target_replies": len(self.partial_target.archive.entries) - 1,
        })
