"""Repair the representation of a verified, archived worker reply."""

from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import json
import re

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
        document = json.loads((directory / "result.json").read_bytes())["document"]
        result = document["native_result"]
        marker = request["prompt"].splitlines()[0]
        if result["stop_reason"] != "completed":
            raise ValueError("Expected a completed worker reply")
        raw = result["answer"]
        calls = (
            (body, answer, checksum) for name, body, answer, _, _, checksum in
            settled(run, "chat", "https://api.deepseek.com/chat/completions")
            if name.startswith(invocation + "-")
        )
        terminal = deque(calls, maxlen=1)
        if not terminal:
            raise ValueError("No official reply for the archived worker output")
        body, answer, checksum = terminal[0]
        (choice,) = answer["choices"]
        if choice["finish_reason"] != "stop" or choice["message"].get("tool_calls") or choice["message"]["content"] != raw:
            raise ValueError("Archived worker output does not match the official final reply")
        if rule == "identical_json_repeat" and marker == "[ModularRSI: analyze]":
            normalized = _identical_repeat(raw, rejection)
        elif rule == "prefaced_json_analysis" and marker == "[ModularRSI: analyze]":
            normalized = _prefaced_json_analysis(raw, rejection, request["prompt"])
        elif rule == "modular_analysis_envelope" and marker == "[ModularRSI: analyze]":
            normalized = _analysis_envelope(raw, rejection)
        elif rule == "modular_empty_list_parenthesis" and marker == "[ModularRSI: analyze]":
            if raw.strip() != "[])" or rejection != "Extra data: line 1 column 3 (char 2)":
                raise ValueError("Expected the archived empty analysis list with one trailing parenthesis")
            normalized = "[]"
        elif rule == "modular_repeated_empty_analysis" and marker == "[ModularRSI: analyze]":
            normalized = _repeated_empty_analysis(raw, rejection)
        elif rule == "missing_analysis_list_opening" and marker == "[ModularRSI: analyze]":
            normalized = _missing_list_opening(raw, rejection)
        elif rule == "extra_review_assessment" and marker == "[ModularRSI: review]":
            normalized = _review_assessment(raw, rejection)
        elif rule == "extra_review_target" and marker == "[ModularRSI: review]":
            normalized = _review_target(raw, rejection, request["prompt"])
        elif rule == "prefaced_fenced_review" and marker == "[ModularRSI: review]":
            normalized = _prefaced_fenced_review(raw, rejection)
        elif rule == "prefaced_json_review" and marker == "[ModularRSI: review]":
            normalized = _prefaced_json_review(raw, rejection)
        elif rule == "terminal_json_review" and marker == "[ModularRSI: review]":
            normalized = _terminal_json_review(raw, rejection)
        elif rule == "prefaced_workbook_analysis" and marker == "[ModularRSI: analyze]":
            normalized = _prefaced_workbook_analysis(raw, rejection)
        elif rule == "trailing_review_comma" and marker == "[ModularRSI: review]":
            normalized = _trailing_review_comma(raw, rejection)
        elif rule == "rrsi_digest_suffix" and marker == "[RRSI: digest]":
            normalized = _rrsi_digest(raw, rejection, request, document, body)
        else:
            raise ValueError("Worker stage does not match its correction")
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


def _missing_list_opening(raw, rejection):
    from trustrsi.integrations.flashrsi.workers import _has_native_fields

    text = raw.strip()
    finding, end = json.JSONDecoder().raw_decode(text)
    if type(finding) is not dict or text[end:].strip() != "]":
        raise ValueError("Expected one complete finding followed by its closing list bracket")
    try:
        json.loads(text)
    except json.JSONDecodeError as error:
        if error.msg != "Extra data" or str(error) != rejection:
            raise ValueError("Worker rejection does not match the sealed analysis") from error
    normalized = "[" + text
    if not _has_native_fields(normalized, list):
        raise ValueError("Recovered finding differs from the native analysis schema")
    return normalized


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


def _analysis_envelope(raw, rejection):
    from trustrsi.integrations.flashrsi.workers import _has_native_fields, modular_json_envelope

    try:
        json.loads(raw.strip())
    except json.JSONDecodeError as error:
        if error.msg != "Extra data" or str(error) != rejection:
            raise ValueError("Worker rejection does not match the archived JSON") from error
    else:
        raise ValueError("Expected a trailing analysis explanation")
    normalized = modular_json_envelope(raw, list)
    if normalized == raw or not _has_native_fields(normalized, list):
        raise ValueError("Archived analysis has no unambiguous native JSON envelope")
    return normalized



def _prefaced_json_analysis(raw, rejection, prompt):
    """Keep one original finding list; let the native validator check its scope."""
    from types import SimpleNamespace
    from flashrsi.algorithms.modular_rsi import ModularRSI
    from trustrsi.integrations.flashrsi.workers import unique_json_suffix

    if rejection != "Expecting value: line 1 column 1 (char 0)":
        raise ValueError("Expected a non-JSON prose preface")
    payload = unique_json_suffix(raw, list)
    if payload == raw:
        raise ValueError("Expected one unambiguous trailing analysis list")
    values = json.loads(payload, object_pairs_hook=_unique_fields)
    if not values:
        raise ValueError("Expected complete original findings, not a substituted empty list")
    decoder = json.JSONDecoder(object_pairs_hook=_unique_fields)
    def context(label):
        marker = "\n" + label + ": "
        if prompt.count(marker) != 1:
            raise ValueError("Missing or ambiguous native analysis context")
        value, _ = decoder.raw_decode(prompt.split(marker, 1)[1])
        return value
    files = context('Editable module files')
    evidence = context('Contrastive task evidence')
    tasks = [SimpleNamespace(task_id=row['task_id']) for row in evidence]
    scope = SimpleNamespace(config=SimpleNamespace(modules={'original': files}, edit_budget=len(values)))
    # Do not supply a field, remap task IDs, or change the proposed action.
    ModularRSI._findings(scope, payload, 'original', tasks)
    return payload


def _repeated_empty_analysis(raw, rejection):
    expected = r"\[\]\n\nReasoning notes \(kept out of the JSON per format rules\): [^\r\n\[\]{}]{1,1000}\n\n\[\]"
    if rejection != "Extra data: line 3 column 1 (char 4)" or not re.fullmatch(expected, raw.strip()):
        raise ValueError("Expected two identical empty analysis lists around the original bounded note")
    return "[]"


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous duplicate worker field")
    return result


def _review_assessment(raw, rejection):
    review = json.loads(raw, object_pairs_hook=_unique_fields)
    if (
        rejection != "ModularRSI review requires boolean accept and non-empty reason"
        or type(review) is not dict or review.keys() != {"accept", "reason", "assessment"}
        or review["accept"] is not True
        or not isinstance(review["reason"], str) or not review["reason"].strip()
        or review["assessment"] != "consistent with requested scope"
    ):
        raise ValueError("Expected the archived review with its redundant assessment")
    return json.dumps({"accept": review["accept"], "reason": review["reason"]}, ensure_ascii=False)


def _review_target(raw, rejection, prompt):
    """Remove only a target duplicated by the one finding and actual diff.

    The original decision and its complete reason remain unchanged. This never
    supplies missing decision fields or repairs a target that disagrees with
    the native review context.
    """
    from pathlib import PurePosixPath

    decoder = json.JSONDecoder(object_pairs_hook=_unique_fields)
    review = json.loads(raw, object_pairs_hook=_unique_fields)
    if (rejection != "ModularRSI review requires boolean accept and non-empty reason"
            or type(review) is not dict or review.keys() != {"accept", "reason", "target"}
            or type(review["accept"]) is not bool or not isinstance(review["reason"], str)
            or not review["reason"].strip() or not isinstance(review["target"], str)
            or not review["target"] or PurePosixPath(review["target"]).is_absolute()
            or ".." in PurePosixPath(review["target"]).parts
            or str(PurePosixPath(review["target"])) != review["target"]
            or not prompt.startswith("[ModularRSI: review]\n")):
        raise ValueError("Expected an otherwise valid review with one redundant target")
    _, separator, context = prompt.partition("\nFindings: ")
    if not separator:
        raise ValueError("Native review findings are missing")
    findings, end = decoder.raw_decode(context)
    tail = context[end:]
    marker = "\nProposed source changes: "
    if not tail.startswith(marker):
        raise ValueError("Native review changes are missing")
    changes, _ = decoder.raw_decode(tail[len(marker):])
    if (not isinstance(findings, list) or len(findings) != 1
            or not isinstance(changes, list) or len(changes) != 1
            or not isinstance(findings[0], dict) or not isinstance(changes[0], dict)
            or findings[0].get("target") != review["target"]
            or changes[0].get("path") != review["target"]
            or not isinstance(changes[0].get("diff"), str) or not changes[0]["diff"].strip()):
        raise ValueError("The redundant review target differs from its finding or proposed diff")
    return json.dumps({"accept": review["accept"], "reason": review["reason"]}, ensure_ascii=False)


def _require_review_rejection(raw, rejection):
    try:
        json.loads(raw.strip())
    except json.JSONDecodeError as error:
        if error.msg != "Expecting value" or str(error) != rejection:
            raise ValueError("Worker rejection does not match the archived review") from error
    else:
        raise ValueError("Expected the original prefaced review rejection")


def _validated_review(payload):
    review = json.loads(payload, object_pairs_hook=_unique_fields)
    if (type(review) is not dict or review.keys() != {"accept", "reason"}
            or type(review["accept"]) is not bool or not isinstance(review["reason"], str)
            or not review["reason"].strip()):
        raise ValueError("The archived review must satisfy the native decision schema")
    return payload


def _prefaced_fenced_review(raw, rejection):
    _require_review_rejection(raw, rejection)
    match = re.fullmatch(r"(?s)(.{1,4000}?)\n```json[ \t]*\r?\n(.*?)\r?\n```", raw.strip())
    if not match or "```" in match[1] or re.search(r"(?m)^[ \t]*[\[{]", match[1]):
        raise ValueError("Expected one fenced review with an unambiguous prose preface")
    return _validated_review(match[2])


def _prefaced_json_review(raw, rejection):
    _require_review_rejection(raw, rejection)
    match = re.fullmatch(r"(?s)[^{}\[\]`]{1,4000}?\n\s*(\{.*\})[ \t]*,?", raw.strip())
    if not match:
        raise ValueError("Expected one native review object after its prose preface")
    return _validated_review(match[1])


def _terminal_json_review(raw, rejection):
    _require_review_rejection(raw, rejection)
    prose, separator, payload = raw.strip().rpartition("\n\n")
    if (
        not separator or not 0 < len(prose) <= 6000
        or re.search(r"(?m)^[ \t]*(?:\{|\[|```)", prose)
        or "\n" in payload
    ):
        raise ValueError("Expected one native review object as the final paragraph")
    return _validated_review(payload)


def _prefaced_workbook_analysis(raw, rejection):
    from trustrsi.integrations.flashrsi.workers import _has_native_fields

    lead, separator, payload = raw.strip().partition("\n\n")
    if (lead != "The workspace is empty, so I'll base the analysis on the supplied evidence only."
            or not separator or rejection != "Expecting value: line 1 column 1 (char 0)"
            or not _has_native_fields(payload, list)):
        raise ValueError("Expected the sealed workbook analysis after its prose preface")
    json.loads(payload, object_pairs_hook=_unique_fields)
    return payload


def _trailing_review_comma(raw, rejection):
    text = raw.strip()
    try:
        json.loads(text)
    except json.JSONDecodeError as error:
        if error.msg != "Extra data" or str(error) != rejection or text[error.pos:] != ",":
            raise ValueError("Expected the original review with a single trailing comma") from error
        return _validated_review(text[:error.pos])
    raise ValueError("The original review has no trailing comma")


def _rrsi_digest(raw, rejection, request, document, body):
    from trustrsi.integrations.flashrsi.workers import validate_rrsi_digest

    opening = "<DIGEST>"
    trailer = "</｜｜DSML｜｜ parameter>\n</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>"
    if rejection != "RRSI digest invalid: Expecting value: line 1 column 1 (char 0)" or not raw.startswith(opening):
        raise ValueError("Expected the witnessed RRSI digest framing rejection")
    encoded = raw.removeprefix(opening)
    value, end = json.JSONDecoder(object_pairs_hook=_unique_fields).raw_decode(encoded)
    if encoded[end:].strip() != trailer:
        raise ValueError("Unexpected trailing material in the archived RRSI digest")
    edits, exported = request.get("edit_inputs"), document["edited_files"]
    if set(edits or ()) != {"trace.json"} or set(exported) != {"trace.json"}:
        raise ValueError("Expected the original read-only digest trace")
    checksum = edits["trace.json"]["sha256"]
    if exported["trace.json"].get("unchanged_sha256") != checksum:
        raise ValueError("The archived digest worker changed its trace")
    traces = {
        row["content"] for row in body["messages"]
        if row.get("role") == "tool" and isinstance(row.get("content"), str)
        and sha256(row["content"].encode()).hexdigest() == checksum
    }
    if len(traces) != 1:
        raise ValueError("The same trace bytes must be present in the archived request")
    trace = json.loads(traces.pop())
    task = re.search(r"(?m)^Task: ([^;]+); lens: ([^;]+); follow-up questions:", request["prompt"])
    if not task or trace["task_id"] != task[1]:
        raise ValueError("The source trace belongs to a different RRSI task")
    validate_rrsi_digest(value, trace, task[1], task[2], end)
    return opening + encoded[:end] + "</DIGEST>"
