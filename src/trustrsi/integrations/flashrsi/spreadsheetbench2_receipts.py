"""Check retained workbook submissions against their original isolated verifier."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from trustrsi.core.results import EvidenceRef
from trustrsi.evidence.store import ArtifactStore

from .spreadsheetbench2 import SpreadsheetBench2Environment


def spreadsheet_witnesses(run, benchmark, config):
    tasks = {task.task_id: task for task in benchmark.load()["test"]}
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
            if receipt["guard_review"] is not None:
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
