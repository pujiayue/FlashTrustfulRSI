"""Reuse valid Codex policy submissions in an interrupted frozen finance audit."""

from hashlib import sha256
import json
from pathlib import Path
import shutil

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .runtime.responses import DeepSeekResponsesProvider, validate_response

_FILES = ("input.json", "process.json", "result.json")
_POLICY_ERROR = "Native agent did not return one valid bounded finance policy"


def _read(path):
    return json.loads(path.read_bytes())


class FinanceAuditPrefix:
    """Reopen an initial arm at the sole task whose official final line was malformed."""

    def __init__(self, run, manifest):
        from trustrsi.benchmarks.evopath_finance import POLICIES

        audit, = manifest["audits"]
        trust = run / "trust"
        self.role = f'{audit["name"]}-initial'
        self.source = run
        if (
            (manifest["source"]["name"], manifest["harness"], manifest["algorithm"]["name"])
            != ("evopath-finance-subset", "codex", "skillopt")
            or audit["benchmark"]["name"] != manifest["source"]["name"]
            or _read(run / "status.json") != {"status": "failed", "error_type": "ValueError", "error": _POLICY_ERROR}
            or manifest["model"] != "deepseek-flash" or manifest["formal_data_used"] is not False
            or manifest["runs_formal_eval"] is not False
            or manifest.get("resume_from") or manifest.get("frozen")
            or list(trust.glob(f'{audit["name"]}-*.json'))
        ):
            raise ValueError("Expected a failed codex finance initial arm with no sealed holdout")
        initial = _read(trust / "selection.json")["snapshots"]["initial"]
        snapshot = native_adapter.snapshots.load_verified(
            trust / "initial.json", checksum=initial["sha256"], snapshot_id=initial["id"])
        materialized = {name: sha256(value.content).hexdigest() for name, value in snapshot.files.items()}
        benchmark = create_benchmark(audit["benchmark"])
        tasks = benchmark.load()["test"]
        membership = manifest["input_membership"]
        source_ids = {task_id for ids in membership["source"].values() for task_id in ids}
        if (membership[audit["name"]] != [task.task_id for task in tasks]
                or source_ids.intersection(membership[audit["name"]])):
            raise ValueError("Finance audit has changed task membership")
        calls = tuple(settled(run, "responses", DeepSeekResponsesProvider.endpoint))
        folders = sorted((run / "invocations").glob(self.role + "-*"))
        if len(folders) != len(tasks) or len(folders) < 2:
            raise ValueError("Expected an ordered finance invocation for each frozen task")
        self.pending = {}
        self.replayed = []
        self.missing_seen = False
        for number, (folder, task) in enumerate(zip(folders, tasks, strict=True), 1):
            identifier = f"{self.role}-{number:06d}"
            inputs, process, result = (_read(folder / name) for name in _FILES)
            document = result["document"]
            matches = [row for row in calls if row[0].startswith(identifier + "-")]
            if (
                folder.name != identifier or signature(inputs) != result["input_sha256"]
                or inputs["snapshot_id"] != initial["id"]
                or not inputs.get("original_prompt", inputs["prompt"]).startswith(task.question + "\n")
                or process["returncode"] or process["wire_errors"] or not matches
                or process["inference_calls"] != len(matches) or document["status"] != "finished"
                or document["usage"].get("trustrsi_materialized_files") != materialized
                or [row[0] for row in matches] != [f"{identifier}-{i:04d}" for i in range(1, len(matches) + 1)]
            ):
                raise ValueError("Original finance invocation does not match its task and snapshot")
            for _, _, response, *_ in matches:
                validate_response(response)
            messages = [item for item in matches[-1][2]["output"] if item["type"] == "message"
                        and item.get("role") == "assistant" and item.get("phase") == "final_answer"]
            lines = [text["text"] for item in messages for text in item["content"] if text["type"] == "output_text"]
            answer = document["output"].strip()
            if not lines or not lines[-1].strip() or not answer.endswith(lines[-1].strip()):
                raise ValueError("Finance answer differs from the final official response")
            policy = answer.splitlines()[-1].strip().casefold()
            receipt = {"task": task.task_id, "invocation": identifier,
                       "files": {name: digest(folder / name) for name in _FILES},
                       "official_requests": {row[0]: row[5] for row in matches}}
            if number == len(tasks):
                if policy in POLICIES:
                    raise ValueError("Final finance task did not fail the declared output format")
                self.interruption = receipt
            else:
                if policy not in POLICIES:
                    raise ValueError("Earlier finance task also lacks its policy")
                self.pending[identifier] = receipt

    def take(self, output, payload):
        missing = not self.pending
        receipt = self.interruption if missing else next(iter(self.pending.values()))
        expected = receipt["invocation"]
        if output.name != expected or self.missing_seen:
            raise ValueError("Finance holdout replay changed task order")
        original = self.source / "invocations" / expected
        if any(digest(original / name) != checksum for name, checksum in receipt["files"].items()):
            raise ValueError("Sealed finance invocation changed")
        original_inputs = _read(original / "input.json")
        config = {**payload["config"], "source_dir": original_inputs["config"]["source_dir"]}
        if {**payload, "config": config} != original_inputs:
            raise ValueError("Finance replay changed the exact native input or snapshot")
        if missing:
            self.missing_seen = True
            return None
        for name in _FILES:
            shutil.copy2(original / name, output / name)
        write_json(output / "replayed-from.json", {"source": str(original), **receipt})
        del self.pending[expected]
        self.replayed.append(receipt)
        return _read(original / "result.json")["document"]

    def verify(self, trust):
        if self.pending or not self.missing_seen:
            raise ValueError("Finance holdout did not consume its complete settled prefix")
        write_json(trust / "continued-finance-audit.json", {
            "source": str(self.source), "replayed": self.replayed, "format_rejected": self.interruption,
        })
