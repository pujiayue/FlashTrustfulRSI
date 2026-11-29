"""Repair the representation of an archived ModularRSI worker reply."""

from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import json

from .provider_receipts import settled


@dataclass(frozen=True)
class SealedWorkerReply:
    invocation: str
    rule: str
    raw: str
    normalized: str
    request_sha256: str

    @classmethod
    def load(cls, run, invocation, rule, rejection):
        directory = run / "invocations" / invocation
        request = json.loads((directory / "input.json").read_bytes())
        result = json.loads((directory / "result.json").read_bytes())["document"]["native_result"]
        marker = request["prompt"].splitlines()[0]
        if result["stop_reason"] != "completed":
            raise ValueError("Expected a completed ModularRSI worker reply")
        raw = result["answer"]
        if rule == "identical_json_repeat" and marker == "[ModularRSI: analyze]":
            normalized = _identical_repeat(raw, rejection)
        elif rule == "extra_review_assessment" and marker == "[ModularRSI: review]":
            normalized = _review_assessment(raw, rejection)
        else:
            raise ValueError("ModularRSI worker stage does not match its correction")
        calls = (
            (answer, checksum) for name, _, answer, _, _, checksum in
            settled(run, "chat", "https://api.deepseek.com/chat/completions")
            if name.startswith(invocation + "-")
        )
        terminal = deque(calls, maxlen=1)
        if not terminal:
            raise ValueError("No official reply for the archived worker output")
        answer, checksum = terminal[0]
        (choice,) = answer["choices"]
        if choice["finish_reason"] != "stop" or choice["message"]["content"] != raw:
            raise ValueError("Archived worker output does not match the official final reply")
        return cls(invocation, rule, raw, normalized, checksum)

    def repair(self, document):
        record = document["native_result"]
        if record["answer"] != self.raw:
            raise ValueError("Archived worker reply changed during replay")
        result = {**document, "native_result": {**record, "answer": self.normalized}}
        witness = {
            "rule": self.rule,
            "raw_sha256": sha256(self.raw.encode()).hexdigest(),
            "normalized_sha256": sha256(self.normalized.encode()).hexdigest(),
            "provider_request_sha256": self.request_sha256,
            "model_calls_added": 0,
        }
        return result, witness


def _identical_repeat(raw, rejection):
    from trustrsi.integrations.flashrsi.workers import identical_json_repeat

    try:
        json.loads(raw)
    except json.JSONDecodeError as error:
        if error.msg != "Extra data" or str(error) != rejection:
            raise ValueError("Worker rejection does not match the archived JSON") from error
    else:
        raise ValueError("Expected the original repeated JSON rejection")
    normalized = identical_json_repeat(raw, list)
    if normalized == raw:
        raise ValueError("Repeated worker reply has distinct or invalid payloads")
    return normalized


def _review_assessment(raw, rejection):
    def fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Ambiguous duplicate review field")
        return result

    review = json.loads(raw, object_pairs_hook=fields)
    if (
        rejection != "ModularRSI review requires boolean accept and non-empty reason"
        or type(review) is not dict or review.keys() != {"accept", "reason", "assessment"}
        or review["accept"] is not True
        or not isinstance(review["reason"], str) or not review["reason"].strip()
        or review["assessment"] != "consistent with requested scope"
    ):
        raise ValueError("Expected the archived review with its redundant assessment")
    return json.dumps({"accept": review["accept"], "reason": review["reason"]}, ensure_ascii=False)
