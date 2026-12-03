"""Verify complete native source invocations preceding a single timed-out tool."""

from collections import Counter
import json

from .invocation_prefix import InvocationPrefix, signature
from .provenance import digest
from .provider_receipts import settled, text_worker_transport


_ENDPOINT = "https://api.deepseek.com/chat/completions"


class CompletedNativeChatPrefix(InvocationPrefix):
    """Reuse completed target and editing Worker invocations backed by Chat receipts."""

    def __init__(self, run, invocations, calls):
        self.source = self.history = run
        self.pending, self.extra, self.tails = {}, {}, {}
        self.used, self.restored_turns = set(), set()
        for folder in invocations:
            names = ("input.json", "process.json", "result.json")
            inputs, process, result = (json.loads((folder / name).read_bytes()) for name in names)
            receipts = calls[folder.name]
            document = result["document"]
            if (
                result["input_sha256"] != signature(inputs) or process["returncode"]
                or process.get("wire_errors") or process["inference_calls"] != len(receipts)
                or document.get("status", document.get("native_result", {}).get("stop_reason"))
                    not in ("finished", "completed")
                or receipts[-1][2]["choices"][0]["finish_reason"] != "stop"
            ):
                raise ValueError("Previous rollout lacks its sealed native completion")
            self.pending[folder.name] = {name: digest(folder / name) for name in names}
        self.original_names = frozenset(self.pending)
        self.legacy_modular_contract = not any(
            json.loads((folder / "input.json").read_bytes())["prompt"].endswith(
                "The decoded evidence must still match the source. The JSON is the sole authoritative payload."
            ) for folder in invocations if folder.name.startswith("worker-")
        )

    def worker_transport(self, provider):
        return provider


class CompletedChatSource(InvocationPrefix):
    """Reuse the prior native source episodes and text-worker responses."""

    def __init__(self, source, invocations, interrupted, limit):
        self.source = self.history = source
        self.interrupted = interrupted
        self.limit = limit
        self.pending = {}
        self.used, self.restored_turns = set(), set()
        self.extra, self.tails = {}, {}
        target_calls = Counter()
        self.worker_calls = {}
        for call, request, response, *_ in settled(source, "chat", _ENDPOINT):
            if call.startswith("source-"):
                invocation, number = call.rsplit("-", 1)
                target_calls[invocation] += 1
                if number != f"{target_calls[invocation]:04d}":
                    raise ValueError("Original source request numbers are not contiguous")
                continue
            if call != f"text-worker-{len(self.worker_calls)+1:08d}":
                raise ValueError("Unexpected worker request in the original source run")
            self.worker_calls[call] = request, response
        self.worker_ids = frozenset(self.worker_calls)
        for invocation in invocations:
            names = ("input.json", "process.json", "result.json")
            inputs, process, result = (json.loads((invocation / name).read_bytes()) for name in names)
            document = result["document"]
            if (
                result["input_sha256"] != signature(inputs)
                or document["status"] != "finished"
                or process["returncode"] or process.get("wire_errors")
                or process["inference_calls"] != target_calls.pop(invocation.name, 0)
                or process["inference_calls"] <= 0
            ):
                raise ValueError("Original source result lacks its complete native receipt")
            self.pending[invocation.name] = {name: digest(invocation / name) for name in names}
        if set(target_calls) != {interrupted}:
            raise ValueError("Original source ledger contains unrelated invocations")

    def take(self, output, payload):
        if output.name == self.interrupted:
            if self.pending or self.worker_calls:
                raise ValueError("The preceding source and worker receipts were not consumed")
            return None
        if output.name in self.pending:
            config = dict(payload["config"])
            if config.pop("_trust_process_cpu_seconds", None) != self.limit:
                raise ValueError("Changed CPU allowance on a sealed trajectory")
            payload = {**payload, "config": config}
        return super().take(output, payload)

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_calls, self.worker_ids)

    def verify_history(self, directory):
        if self.worker_calls:
            raise ValueError("Unconsumed worker receipts remain")
        super().verify_history(directory)
