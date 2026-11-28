"""Replay a settled τ² source episode through the pinned simulator without inference."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .tau2 import TauRetailEnvironment

_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


class _RecordedRole:
    def __init__(self, rows, budget):
        self.rows = {call: (request, response) for call, request, response, *_ in rows}
        self.budget = SimpleNamespace(per_call_output=budget)

    def invoke(self, protocol, body, request_id):
        request, response = self.rows[request_id]
        current = {"stream": False, "thinking": {"type": "disabled"}, **body}
        _require(
            protocol == "chat" and current == request,
            "Native simulator or judge request differs from the archived request",
        )
        self.rows.pop(request_id)
        return response


class TauFirstEpisodePrefix:
    def __init__(self, binding, recipe, image, upstream):
        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        self.original = old = _read(manifest)
        self.failure_file = self.source / "environment-tau2-retail/000001.json"
        failure = self.failure = _read(self.failure_file)
        _require(
            digest(manifest) == binding["manifest_sha256"]
            and old["harness"] == "pi"
            and old["source"]["name"] == "tau2"
            and old["model"] == "deepseek-flash"
            and old["runs_formal_eval"] is False
            and old["image"] == image
            and old["upstream_commit"] == upstream
            and not old.get("invocation_prefix")
            and _read(self.source / "status.json")["status"] == "failed"
            and not (self.source / "trust/selection.json").exists()
            and list(self.failure_file.parent.glob("*.json")) == [self.failure_file]
            and failure["status"] == "failed"
            and failure["child_exit"] == 1
            and not failure["timeout"]
            and not failure["inference_failures"],
            "Expected the isolated first τ² Retail episode stopped at the native recorder",
        )
        for key, value in recipe.items():
            if key != "invocation_prefix":
                _require(old.get(key) == value, f"τ² continuation changed {key}")
        self.ledgers = {
            role: tuple(settled(self.source, role, _CHAT))
            for role in ("chat", "simulator", "judge")
        }
        self.roles = {}
        for role in ("simulator", "judge"):
            rows = self.ledgers[role]
            _require(
                len(rows) == failure["role_calls"].get(role, 0)
                and all(
                    call == f"tau2-1-{role}-{index}"
                    for index, (call, *_) in enumerate(rows, 1)
                ),
                f"Missing settled τ² {role} receipts",
            )
            self.roles[role] = _RecordedRole(rows, old["budget"]["per_call_output"])
        rows = [item for ledger in self.ledgers.values() for item in ledger]
        self.usage = {
            "requests": len(rows),
            "input_tokens": sum(entry[3] for entry in rows),
            "output_tokens": sum(entry[4] for entry in rows),
        }
        self.spent = settled_spend(self.source, self.usage["requests"])
        self.used = False

    async def recover(self):
        benchmark = create_benchmark(self.original["source"])
        splits = benchmark.load()
        (self.task,) = (
            task
            for split in ("train", "dev")
            for task in splits[split]
            if task.task_id == self.failure["task_id"]
        )
        snapshot = self.failure["snapshot_id"]
        native_adapter.snapshots.load_verified(
            self.source / "trust/initial.json", snapshot_id=snapshot
        )
        invocations = sorted((self.source / "invocations").iterdir())
        archived = iter(invocations)
        self.turns = []
        observed_calls = [row[0] for row in self.ledgers["chat"]]

        async def read_turn(prompt):
            directory = next(archived)
            files = [
                directory / file
                for file in ("input.json", "process.json", "result.json")
            ]
            inputs, process, result = map(_read, files)
            document = result["document"]
            calls = [
                id_ for id_ in observed_calls if id_.startswith(directory.name + "-")
            ]
            _require(
                directory.name == f"source-{len(self.turns) + 1:06d}"
                and signature(inputs) == result["input_sha256"]
                and inputs["snapshot_id"] == snapshot
                and inputs.get("original_prompt", inputs["prompt"]) == prompt
                and process["returncode"] == 0
                and not process.get("wire_errors")
                and process["inference_calls"] == len(calls) > 0
                and document["status"] == "finished",
                "A retained τ² target turn does not match its sealed request and reply",
            )
            self.turns.append(
                {str(path.relative_to(self.source)): digest(path) for path in files}
            )
            for call in calls:
                observed_calls.remove(call)
            return native_adapter.records.decode(
                {key: value for key, value in document.items() if key != "task"},
                task=None,
            )

        agent = SimpleNamespace(
            name="pi", snapshot=SimpleNamespace(id=snapshot), run=read_turn
        )
        with TemporaryDirectory(prefix="trustrsi-tau-replay-") as work:
            runtime = TauRetailEnvironment(
                SimpleNamespace(
                    directory=work,
                    native_benchmarks=(benchmark,),
                    config=self.original["environments"][0],
                )
            )
            runtime.prepare((self.task,))
            self.trajectory = await runtime.run(
                agent,
                self.task,
                host_simulator=self.roles["simulator"],
                host_judge=self.roles["judge"],
            )
        _require(
            not observed_calls
            and len(self.turns) == len(invocations)
            and not any(role.rows for role in self.roles.values()),
            "The τ² replay did not consume the complete original episode",
        )

    def remaining_budget(self, budget):
        return replace(
            budget,
            **{name: getattr(budget, name) - used for name, used in self.usage.items()},
        )

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        async def run(agent, task):
            if self.used:
                return await runtime(agent, task)
            _require(
                agent.snapshot.id == self.failure["snapshot_id"] and task == self.task,
                "Native run did not start with the recovered τ² episode",
            )
            self.used = True
            return self.trajectory

        return run

    def verify_history(self, directory):
        _require(self.used, "The native run did not use the recovered τ² episode")
        write_json(
            directory / "continued-prefix.json",
            {
                "source": str(self.source),
                "original_receipt_sha256": digest(self.failure_file),
                "replayed_target_turns": self.turns,
                "replayed_requests": self.usage["requests"],
                "native_task_id": self.task.task_id,
                "new_model_calls_in_replay": 0,
                "record": native_adapter.trajectory_record(self.trajectory),
            },
        )
