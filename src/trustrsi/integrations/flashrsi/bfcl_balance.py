"""Replay the interrupted Pi source transport using settled BFCL developer receipts."""

import json
import re

from .balance_source import BalanceFirstChat


def _normalize(request):
    """Ignore only Pi's disposable paths and timestamps in its empty-directory listing."""
    messages = list(request["messages"])
    system = messages[0]
    text, references = re.subn(
        r"/tmp/checkout-[a-z0-9_]{8}(?=/runtime/pi_native/reference|/AGENTS\.md)", "<checkout>",
        system["content"],
    )
    text, work = re.subn(r"(?m)^/tmp/flashrsi-pi-[a-z0-9_]{8}/work$", "<work>", text)
    if system["role"] != "system" or references != 4 or work != 1:
        raise ValueError("Unexpected Pi system path declarations")
    messages[0] = {**system, "content": text}
    if len(messages) >= 5:
        tool = messages[4]
        if tool["role"] != "tool":
            raise ValueError("Expected the archived Pi directory observation")
        rows = tool["content"].splitlines(keepends=True)
        if len(rows) != 5 or rows[0].strip() != "total 0" or rows[3].strip() != "---":
            raise ValueError("Expected the archived empty Pi directory")
        stamp = r"[A-Z][a-z]{2} +[0-9]{1,2} (?:[0-9]{2}:[0-9]{2}|[0-9]{4})"
        for index, entry in [(1, r"\."), (2, r"\.\.")]:
            rows[index], count = re.subn(
                r"(?<=nogroup )(\d+) " + stamp + " (?=" + entry + r"$)",
                r"\1 <mtime> ", rows[index],
            )
            if count != 1:
                raise ValueError("Unexpected Pi directory listing metadata")
        rows[4], count = re.subn(r"^/tmp/flashrsi-pi-[a-z0-9_]{8}/work$", "<work>", rows[4])
        if count != 1:
            raise ValueError("Unexpected Pi current work path")
        messages[4] = {**tool, "content": "".join(rows)}
    return {**request, "messages": messages}


class BFCLBalanceFirstCall(BalanceFirstChat):
    scope = ("bfcl", "rrsi", "pi")
    rejected_turn = 3
    normalize = staticmethod(_normalize)

    @staticmethod
    def check_environment(source):
        receipt = json.loads((source / "environment-bfcl/000001.json").read_bytes())
        if receipt["status"] != "failed" or receipt["tools"] or receipt["handoffs"]:
            raise ValueError("Expected the original partial BFCL episode")
