"""Preserve JobBench source submissions across a development budget stop."""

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
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json


_ENDPOINT = "https://api.deepseek.com/chat/completions"
_OUTPUT_MTIME = re.compile(r"(?m)^(d[rwx-]{9}\s+\d+\s+root\s+root\s+\d+)\s+"
                           r"[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}\s+\.$")


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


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

    def __init__(self, inputs, requests):
        self.inputs = inputs
        self.requests = deque(requests)
        self.replayed = []

    @property
    def used(self):
        return not self.requests

    def bind(self, directory, payload, invoke):
        config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
        _require({**payload, "config": config} == self.inputs, "JobBench target input changed")

        def call(protocol, body, request_id=None):
            if self.used:
                return invoke(protocol, body, request_id=request_id)
            name, expected, response, _, _, checksum = self.requests[0]
            ordinal = name.rsplit("-", 1)[-1]
            actual = {"thinking": {"type": "disabled"}, "stream": False, **body}
            if "max_completion_tokens" in actual:
                actual["max_tokens"] = actual.pop("max_completion_tokens")
            _require(protocol == "chat" and request_id == f"{self.invocation}-{ordinal}"
                     and _jobbench_request(actual) == _jobbench_request(expected),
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
        _require(digest(manifest) == binding["manifest_sha256"]
                 and old["image"] == image and old["upstream_commit"] == upstream
                 and old["harness"] == "opencode" and old["algorithm"]["name"] == "gepa"
                 and old["source"]["name"] == "jobbench" and old["worker"]["type"] == "llm"
                 and old["runs_formal_eval"] is False and old["model"] == "deepseek-flash"
                 and not old.get("invocation_prefix") and not (run / "trust/selection.json").exists()
                 and _read(run / "status.json")["status"] == "failed",
                 "Expected a native JobBench GEPA development budget stop")
        budget = recipe["budget"]
        _require({**old["budget"], "requests": budget["requests"], "input_tokens": budget["input_tokens"]}
                 == budget and budget["requests"] > old["budget"]["requests"]
                 and budget["input_tokens"] > old["budget"]["input_tokens"],
                 "Only native JobBench request and input-token budgets may increase")
        for key in set(recipe) - {"invocation_prefix", "budget"}:
            _require(old.get(key) == recipe[key], f"JobBench continuation changed {key}")

        chat, judge = (list(settled(run, role, _ENDPOINT)) for role in ("chat", "judge"))
        ledger = ledger_status(run / "provider-chat")
        self.usage = {"requests": len(chat), "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
        self.spent = settled_spend(run, len(chat) + len(judge))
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
        _require(bool(worker), "Missing sealed GEPA worker replies")
        self.worker = worker
        self.worker_ids = frozenset(worker)
        self.queue, self.proof = self._source_episodes(old, target, judge_episodes)
        _require(not judge_episodes and len(target) == 1, "Open JobBench receipt groups")
        (pending, requests), = target.items()
        _require(pending == f"source-{len(self.proof)+1:06d}", "Unexpected unfinished source episode")
        location = run / "invocations" / pending
        inputs, process, result = self._invocation(location, requests, expected_status="error")
        count = len(requests) + 1
        _require(process["inference_calls"] == count
                 and process["wire_errors"] == [{"error_type": "BudgetExceeded", "calls": count}],
                 "JobBench source did not stop before its next request")
        self.missing = f"{pending}-{count:04d}"
        self.partial_target = JobBenchTargetTail(inputs, requests)

    @staticmethod
    def _invocation(folder, requests, *, expected_status):
        inputs, process, result = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
        _require(signature(inputs) == result["input_sha256"] and process["returncode"] == 0
                 and result["document"]["status"] == expected_status and bool(requests)
                 and [row[0] for row in requests] == [f"{folder.name}-{i:04d}" for i in range(1, len(requests)+1)],
                 "JobBench invocation did not match its settled request order")
        return inputs, process, result["document"]

    def _source_episodes(self, recipe, target, judges):
        run = self.source
        benchmark = create_benchmark(recipe["source"])
        splits = benchmark.load()
        tasks = {t.task_id: t for split in ("train", "dev") for t in splits[split]}
        queue, proof = deque(), []
        for path in sorted((run / "trust/native/trajectories").glob("*.json")):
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
        write_json(trust/"continued-prefix.json", {
            "source": str(self.source), "reused_episodes": self.proof,
            "reused_partial_requests": self.partial_target.replayed,
            "first_unbilled_request": self.missing,
        })
