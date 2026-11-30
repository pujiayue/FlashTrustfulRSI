"""Recover a clean RSE workload stopped before its next billable workbook turn."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile

from trustrsi.evidence.final_answer import SourceBudgetTail
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled

from .rse_receipts import _read, verified_rse_rollout
from .rse_workbooks import RSEWorkbookTools


def same_workbook(left, right):
    """Match every workbook part, ignoring only the save timestamp."""
    with ZipFile(left) as a, ZipFile(right) as b:
        names = sorted(a.namelist())
        if names != sorted(b.namelist()) or len(names) != len(set(names)):
            return False
        for name in names:
            before, after = a.read(name), b.read(name)
            if before == after:
                continue
            if name != "docProps/core.xml":
                return False
            roots = [ElementTree.fromstring(value) for value in (before, after)]
            for root in roots:
                timestamp = root.find("{http://purl.org/dc/terms/}modified")
                if timestamp is None:
                    return False
                timestamp.text = ""
            if ElementTree.tostring(roots[0]) != ElementTree.tostring(roots[1]):
                return False
    return True


class _SubmittedWorkbookBudgetTail(SourceBudgetTail):
    def __init__(self, run, invocation, identity, previous):
        super().__init__(run, invocation, 5, environment=identity, live_invocation="source-000001")
        self.previous = previous
        self.previous_digest = digest(previous)

    def bind(self, invoke, out):
        self.submission = out.parents[1] / "environment-rse-workbook/000001/submission.xlsx"
        return super().bind(invoke, out)

    def matches_request(self, current, archived):
        if current == archived:
            return True
        if self.index != len(self.replies) or not self.submission.is_file():
            return False
        observed = current["messages"][-1]
        recorded = archived["messages"][-1]
        if observed["role"] != "tool" or recorded["role"] != "tool":
            return False
        old, new = json.loads(recorded["content"]), json.loads(observed["content"])
        if (old != {"submitted": True, "sha256": self.previous_digest}
                or new != {"submitted": True, "sha256": digest(self.submission)}
                or not same_workbook(self.previous, self.submission)):
            return False
        checked = {**observed, "content": recorded["content"]}
        return {**current, "messages": [*current["messages"][:-1], checked]} == archived


class WorkbookBudgetBoundary:
    """A checked source episode and the paid native history preceding it."""

    unbilled_worker = "worker-000017"

    def __init__(self, run, bench, scorer, source_tasks, calls):
        manifest = _read(run / "manifest.json")
        saved = tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
        if (manifest["harness"] != "miniagent" or manifest["algorithm"]["name"] != "modular_rsi"
                or manifest["replayed_usage"]["requests"] + len(saved) != manifest["budget"]["requests"]
                or len(saved) != 232 or "'message': 'BudgetExceeded'" not in _read(run / "status.json")["error"]):
            raise ValueError("Expected a sealed RSE run at its unbilled request ceiling")
        originals = run / "invocations"
        workbook_root = run / "environment-rse-workbook"
        sources = sorted(originals.glob("source-*"))
        if [path.name for path in sources] != [f"source-{i:06d}" for i in range(1, 16)]:
            raise ValueError("Unexpected source sequence at the workbook budget boundary")

        self.episodes, self.receipts = [], []
        traces = {}
        native = run / "trust/native/trajectories"
        for trace in sorted(native.glob("*.json")):
            record = _read(trace)
            for row in record.get("trajectories", []):
                artifact = Path(row["messages"][-1]["artifact"]).resolve()
                if artifact.is_relative_to(workbook_root):
                    index = int(artifact.relative_to(workbook_root).parts[0])
                    if index in traces:
                        raise ValueError("A single workbook episode was recorded more than once")
                    traces[index] = trace
        if sorted(traces) != list(range(1, 14)):
            raise ValueError("The previously graded workbook episodes are incomplete")
        for index, invocation in enumerate(sources[:13], 1):
            trace = traces[index]
            snapshot = _read(trace)["snapshot_id"]
            row, _, event, observed = verified_rse_rollout(
                run, trace, invocation.name, bench, scorer, source_tasks, snapshot, saved,
            )
            if calls.pop(invocation.name, None) != ["success"] * len(observed):
                raise ValueError("The workbook episode does not match its paid requests")
            self.episodes.append((snapshot, row))
            self.receipts.append({"trajectory": str(trace), "sha256": digest(trace),
                                  "workbook_sha256": event["workbook_sha256"], "task_id": row.task.task_id,
                                  "official_replies": len(observed), "scores": dict(row.metrics)})

        pending, next_unbilled = sources[-2:]
        self.expected = _read(pending / "input.json")
        partial = _read(pending / "result.json")
        proc = _read(pending / "process.json")
        evidence = _read(workbook_root / "000014/execution.json")
        submission = workbook_root / "000014/submission.xlsx"
        identity = self.expected["environment"]
        if (
            signature(self.expected) != partial["input_sha256"] or proc["returncode"]
            or proc["inference_calls"] != 6 or calls.pop(pending.name, None) != ["success"] * 5
            or evidence["status"] != "incomplete"
            or any(evidence[key] != value for key, value in identity.items())
            or not submission.is_file()
        ):
            raise ValueError("The pending workbook does not match its five settled turns")
        _, _, source, checksum = scorer.tasks[identity["task_id"], identity["task_checksum"]]
        if checksum != identity["input_workbook_sha256"]:
            raise ValueError("The pending workbook input changed")
        with TemporaryDirectory(prefix="trustrsi-rse-budget-") as scratch:
            tools = RSEWorkbookTools(source, Path(scratch) / "submission.xlsx", identity)
            for observation in evidence["tools"]:
                body = {key: observation[key] for key in ("name", "arguments")}
                result = tools.call(body)
                if body["name"] == "workbook_submit" and result == {
                    "submitted": True, "sha256": digest(tools.output),
                } and same_workbook(submission, tools.output):
                    result = {**result, "sha256": digest(submission)}
                if result != observation["result"]:
                    raise ValueError("A settled workbook tool outcome no longer reproduces")
            if not tools.submitted:
                raise ValueError("The archived workbook submission could not be reconstructed")
        self._check_unbilled(next_unbilled, calls)
        self._check_unbilled(originals / self.unbilled_worker, calls)
        self.tails = {"source-000001": _SubmittedWorkbookBudgetTail(run, pending, identity, submission)}
        self.history_event_count = self._history_end(run, identity)

    @staticmethod
    def _check_unbilled(path, calls):
        inputs = _read(path / "input.json")
        result = _read(path / "result.json")
        process = _read(path / "process.json")
        doc = result["document"]["native_result"]
        if (
            path.name in calls or signature(inputs) != result["input_sha256"]
            or inputs["editing"] or process["returncode"] or process["inference_calls"] != 1
            or doc["usage"] or doc["turns"] != 1 or "'message': 'BudgetExceeded'" not in doc["stop_reason"]
        ):
            raise ValueError("The archived tail contains an unresolved billed invocation")

    def _history_end(self, run, identity):
        history = _read(run / "trust/events.json")
        failures = [event for event in history if event["kind"] == "contrast_error"]
        if len(failures) != 2 or failures[1]["sequence"] != failures[0]["sequence"] + 1:
            raise ValueError("Expected the original budget-stopped pair of workbook observations")
        for event in failures:
            record = _read(run / "trust/native/trajectories" / f"{event['native_sequence']:05d}-contrast_error.json")
            if (record["task_ids"] != [identity["task_id"]] or record["snapshot_id"] != self.expected["snapshot_id"]
                    or record["error_message"] != "RSE workbook task needs a finished native run and an explicit submission"):
                raise ValueError("The recorded budget stop does not belong to the next workbook")
        return failures[0]["sequence"] - 1

    def take(self, output, payload):
        if output.name in self.tails:
            actual = {**payload, "config": {**payload["config"], "source_dir": self.expected["config"]["source_dir"]}}
            if actual != self.expected:
                raise ValueError("The next workbook request differs from the archived input")

    def verify(self):
        if not self.tails["source-000001"].resumed:
            raise ValueError("The workbook run did not resume its original first unbilled turn")
