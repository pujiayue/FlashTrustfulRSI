"""Resume a partially judged RSE batch at the missing native workbook submission."""

from collections import deque
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.benchmarks.spreadsheet_grading import recalc
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.legacy.searchqa_deepseek_dev import SearchQAFlashTransport
from trustrsi.provider import write_json

from .rse_workbooks import RSEWorkbookEnvironment


_ENDPOINT = "https://api.deepseek.com/chat/completions"
_INSTRUCTION = {"role": "user", "content": (
    "Use the real workbook_submit tool now to deliver the current workbook. "
    "Then state what was actually completed. Text that imitates a tool call cannot submit a workbook."
)}


def _read(path):
    return json.loads(path.read_bytes())


def _verified_episode(folder, receipt, calls, environment):
    inputs, process, result = (_read(folder / name) for name in ("input.json", "process.json", "result.json"))
    document = result["document"]["native_result"]
    identity = inputs["environment"]
    task, episode, _, source_sha = environment.tasks[identity["task_id"], identity["task_checksum"]]
    record = _read(receipt)
    event = record["verifier"]
    submitted = receipt.with_name("submission.xlsx")
    recalculated = receipt.parent / "recalculated" / "submission.xlsx"
    (final,) = calls[-1][2]["choices"]
    if (
        result["input_sha256"] != signature(inputs) or inputs["editing"] or process["returncode"]
        or process["inference_calls"] != len(calls) or document["stop_reason"] != "completed"
        or final["finish_reason"] != "stop" or final["message"]["content"] != document["answer"]
        or record["status"] != "completed" or event["snapshot_id"] != inputs["snapshot_id"]
        or event["judge_image"] != environment.image or event["scorer_sha256"] != environment.scorer_sha
        or identity["input_workbook_sha256"] != source_sha or any(event[k] != v for k, v in identity.items())
        or Path(event["artifact"]).resolve() != recalculated
        or digest(submitted) != event["submission_sha256"] or digest(recalculated) != event["workbook_sha256"]
    ):
        raise ValueError("RSE original model transcript and workbook submission disagree")
    with TemporaryDirectory(prefix="trustrsi-rse-regrade-") as temporary:
        artifact = recalc(submitted, Path(temporary) / "recalculated", environment.image)
        passed, _ = environment.compare(episode["golden"], artifact, episode["instruction_type"],
                                        episode["target"]["answer_position"])
    if passed is not event["passed"]:
        raise ValueError("The preserved RSE workbook failed independent regrading")
    row = native_adapter.records.decode({
        "status": "finished", "output": document["answer"],
        "messages": [*document["messages"], *record["tools"], event],
        "usage": {"model_calls": document["usage"], "turns": document["turns"]},
    }, task=task)
    return inputs["snapshot_id"], task, row


class _DeliveryTail:
    """Restore native tool state before the original no-tools deadline."""

    remaining = 54

    def __init__(self, original, calls, cap):
        self.inputs = original
        self.archive = calls[:-2]
        self.tools = self.archive[-1][1]["tools"]
        self.boundary = {**calls[-2][1], "tool_choice": "auto", "tools": self.tools}
        self.position = 0
        self.resumed = False
        self.tails = {"source-000001": self}
        self.cap = cap

    def witness(self, request_id):
        return {"resumed_call": request_id, "archived_context_sha256": signature(self.boundary),
                "archived_requests": {row[0]: row[5] for row in self.archive}}

    def take(self, directory, payload):
        expected = self.inputs
        config = {**payload["config"], "source_dir": expected["config"]["source_dir"]}
        if directory.name not in self.tails or {**payload, "config": config} != expected:
            raise ValueError("RSE workbook resumed with a different task or candidate snapshot")

    def bind(self, invoke, destination):
        normalizer = SearchQAFlashTransport(SimpleNamespace(
            budget=SimpleNamespace(per_call_output=self.cap), invoke=lambda _, value, **kwargs: value,
        ))

        def transport(protocol, body, request_id=None):
            if self.resumed:
                return invoke(protocol, body, request_id=request_id)
            expected_id = f"{destination.name}-{self.position + 1:04d}"
            if protocol != "chat" or request_id != expected_id:
                raise ValueError("RSE replay was called out of order")
            actual = {"stream": False, "thinking": {"type": "disabled"}, **normalizer.invoke(protocol, body)}
            if self.position < len(self.archive):
                _, expected, reply, *_ = self.archive[self.position]
                if actual != expected:
                    raise ValueError(f"RSE live workbook observation differs at {request_id}")
                self.position += 1
                return reply
            if actual != self.boundary:
                raise ValueError("RSE submission recovery changed the archived workbook context")
            tool, = (tool for tool in self.tools if tool["function"]["name"] == "workbook_submit")
            self.resumed = True
            write_json(destination / "continued-rse-delivery.json", self.witness(request_id))
            result = invoke(protocol, {**body, "messages": [*body["messages"], _INSTRUCTION], "tools": [tool],
                            "tool_choice": {"type": "function", "function": {"name": "workbook_submit"}}},
                            request_id=request_id)
            choice, = result["choices"]
            call, = choice["message"].get("tool_calls") or ()
            if (choice["finish_reason"] != "tool_calls" or call["function"]["name"] != "workbook_submit"
                    or json.loads(call["function"]["arguments"]) != {}):
                raise ValueError("The named RSE submission did not return its declared empty argument object")
            return result

        return transport

    def verify_export(self, document):
        if not self.resumed or document["native_result"]["stop_reason"] != "completed":
            raise ValueError("RSE native workbook delivery did not finish")


class RSEWorkbookDeliveryPrefix:
    """Reuse completed native grades and resume only the candidate that did not submit."""

    def __init__(self, binding, recipe, image, upstream):
        self.source = run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old, state = _read(manifest), _read(run / "status.json")
        expected_binding = {"directory", "manifest_sha256", "rse_workbook_delivery_prefix"}
        if (
            set(binding) != expected_binding | {"delivery_retry"}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            != ("rse-spreadsheetbench-verified", "opro", "miniagent")
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["worker"]["type"] != "llm"
            or old["upstream_commit"] != upstream or old["image"] != image or old.get("invocation_prefix")
            or old["source"]["conditions"] or (run / "trust/selection.json").exists()
            or state != {"status": "failed", "error_type": "ValueError", "error":
                         "RSE workbook task needs a finished native run and an explicit submission"}
            or any(old.get(k) != v for k, v in recipe.items() if k != "invocation_prefix")
        ):
            raise ValueError("Expected the original clean OPRO workbook delivery interruption")
        batch = tuple(settled(run, "chat", _ENDPOINT))
        bounds = (6, 14, 7, 49)
        names = [f"source-{i:06d}" for i in range(1, 5)]
        worker = "text-worker-00000001"
        if [row[0] for row in batch] != [
            f"{name}-{turn:04d}" for name, length in zip(names, bounds) for turn in range(1, length + 1)
        ] + [worker]:
            raise ValueError("RSE original workbook calls are incomplete or out of order")
        bench = create_benchmark(old["source"])
        config, = old["environments"]
        environment = RSEWorkbookEnvironment(SimpleNamespace(
            directory=run, config=config, native_benchmarks=(bench,)))
        splits = bench.load()
        environment.prepare((*splits["train"], *splits["dev"]))
        workbook_root = run / "environment-rse-workbook"
        self.pending = deque()
        self.witnesses = []
        for i, name in enumerate(names[:3], 1):
            folder = run / "invocations" / name
            receipt = workbook_root / f"{i:06d}" / "execution.json"
            episode = _verified_episode(folder, receipt, [row for row in batch if row[0].startswith(name)], environment)
            self.pending.append(episode)
            self.witnesses.append({"invocation": name, "task": episode[1].task_id, "receipt": str(receipt),
                                   "sha256": digest(receipt)})
        last = run / "invocations" / names[-1]
        inputs, process, result = (_read(last / name) for name in ("input.json", "process.json", "result.json"))
        incomplete = _read(workbook_root / "000004/execution.json")
        tail = tuple(row for row in batch if row[0].startswith(names[-1]))
        choices = [row[2]["choices"][0] for row in tail[-2:]]
        if (
            inputs["config"]["max_turns"] != 48 or signature(inputs) != result["input_sha256"]
            or process["returncode"] or process["inference_calls"] != len(tail)
            or incomplete["status"] != "incomplete" or (workbook_root / "000004/submission.xlsx").exists()
            or {k: incomplete[k] for k in inputs["environment"]} != inputs["environment"]
            or [row[1]["tool_choice"] for row in tail[-2:]] != ["none", "none"]
            or any(row[1].get("tools") for row in tail[-2:])
            or any(choice["finish_reason"] != "stop" or choice["message"].get("tool_calls") for choice in choices)
            or "invoke name=\"workbook_submit\"" not in choices[0]["message"]["content"]
        ):
            raise ValueError("The interrupted RSE candidate does not match the observed submission deadline")
        self.miniagent_prefix = _DeliveryTail(inputs, tail, old["budget"]["per_call_output"])
        retry = binding["delivery_retry"]
        prior = Path(retry["directory"]).resolve()
        previous = _read(prior / "manifest.json")
        if (set(retry) != {"directory", "manifest_sha256"} or prior == run
                or retry["manifest_sha256"] != digest(prior / "manifest.json")
                or _read(prior / "status.json") != state or previous["image"] != image
                or previous["upstream_commit"] != upstream
                or previous.get("invocation_prefix") != {k: binding[k] for k in expected_binding}
                or any(previous.get(k) != v for k, v in recipe.items() if k != "invocation_prefix")):
            raise ValueError("Expected the original narrowly continued RSE submission attempt")
        (retry_call,) = tuple(settled(prior, "chat", _ENDPOINT))
        call_id, request, response, *_ = retry_call
        choice, = response["choices"]
        folder = prior / "invocations/source-000001"
        if (
            call_id != "source-000001-0048"
            or request != {**self.miniagent_prefix.boundary,
                           "messages": [*self.miniagent_prefix.boundary["messages"], _INSTRUCTION]}
            or choice["finish_reason"] != "stop" or choice["message"].get("tool_calls")
            or _read(folder / "continued-rse-delivery.json") != self.miniagent_prefix.witness(call_id)
            or (prior / "environment-rse-workbook/000001/submission.xlsx").exists()
        ):
            raise ValueError("The first RSE continuation did not stop at the recorded text-only reply")
        self.retry_receipt = {"source": str(prior), "call": call_id, "request_sha256": retry_call[5]}
        self.worker = {worker: (batch[-1][1], batch[-1][2])}
        self.worker_ids = frozenset(self.worker)
        self.usage = {"requests": len(batch) + 1, "input_tokens": sum(row[3] for row in batch) + retry_call[3],
                      "output_tokens": sum(row[4] for row in batch) + retry_call[4]}
        self.spent = settled_spend(run, len(batch)) + settled_spend(prior, 1)

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - used for key, used in self.usage.items()})

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker, self.worker_ids)

    def bind(self, runtime):
        async def run(agent, task):
            if not self.pending:
                if self.worker:
                    raise ValueError("RSE did not consume the original worker reply before the pending candidate")
                return await runtime(agent, task)
            snapshot, expected, row = self.pending.popleft()
            if task != expected or agent.snapshot.id != snapshot:
                raise ValueError("RSE reused an unrelated episode or snapshot")
            return row
        return run

    def verify_history(self, directory):
        earlier = _read(self.source / "trust/events.json")
        current = _read(directory / "events.json")
        if (self.pending or self.worker or not self.miniagent_prefix.resumed or not earlier
                or current[:len(earlier)] != earlier):
            raise ValueError("RSE did not preserve its original native baseline and worker")
        write_json(directory / "continued-rse-delivery.json", {
            "source": str(self.source), "reused": self.witnesses, "previous_text_only": self.retry_receipt,
        })
