"""Resume a read-only OpenClaw workbook transcript after an official balance rejection."""

import json

from .balance_source import BalanceFirstChat


class SpreadsheetBalanceFirstCall(BalanceFirstChat):
    scope = ("spreadsheetbench2", "opro", "openclaw")
    rejected_turn = 14

    @staticmethod
    def check_environment(source):
        receipt = json.loads((source / "environment-spreadsheetbench2/000001.json").read_bytes())
        read_only = {"workbook_sheets", "workbook_scan_errors", "workbook_read"}
        if (
            receipt["status"] != "failed" or receipt["phase"] != "harness"
            or receipt["submission"] is not None or not receipt["tools"]
            or any(row["name"] not in read_only for row in receipt["tools"])
        ):
            raise ValueError("Expected a read-only workbook episode with no submission or native verdict")
