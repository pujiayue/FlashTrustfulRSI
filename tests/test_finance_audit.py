"""Replay earlier finance answers without repeating or relaxing task membership."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.finance_audit import FinanceAuditPrefix


class FinanceAuditReplayTests(unittest.TestCase):
    def test_only_the_original_missing_task_can_run(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            prefix = FinanceAuditPrefix.__new__(FinanceAuditPrefix)
            prefix.source = root / "original"
            prefix.replayed = []
            prefix.missing_seen = False
            recorded = [
                {"prompt": f"task-{ordinal}", "config": {"source_dir": str(prefix.source / "seed")}}
                for ordinal in (1, 2)
            ]
            saved = []
            for ordinal, value in enumerate(recorded, 1):
                name = f"finance-initial-{ordinal:06d}"
                run = prefix.source / "invocations" / name
                run.mkdir(parents=True)
                records = {"input.json": value, "process.json": {"returncode": 0},
                           "result.json": {"document": {"output": "fundamental"}}}
                for file, contents in records.items():
                    (run / file).write_text(json.dumps(contents))
                saved.append({"invocation": name, "files": {file: digest(run / file) for file in records}})

            prefix.pending = {saved[0]["invocation"]: saved[0]}
            prefix.interruption = saved[1]
            outputs = [root / row["invocation"] for row in saved]
            for path in outputs:
                path.mkdir()
            first, last = [{**value, "config": {"source_dir": str(root / "seed")}} for value in recorded]
            with self.assertRaisesRegex(ValueError, "task order"):
                prefix.take(outputs[1], last)
            self.assertEqual(prefix.take(outputs[0], first), {"output": "fundamental"})
            with self.assertRaisesRegex(ValueError, "exact native input"):
                prefix.take(outputs[1], {**last, "prompt": "a different task"})
            self.assertIsNone(prefix.take(outputs[1], last))
            prefix.verify(root / "trust")
            with self.assertRaisesRegex(ValueError, "task order"):
                prefix.take(outputs[1], last)
