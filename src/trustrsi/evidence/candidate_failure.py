"""Preserve an isolated candidate error for the native screening decision."""

from dataclasses import dataclass
import json

from .provenance import digest


_ERRORS = {
    ("darwinx", "opencode", "searchqa"):
        "cannot access local variable 'assistant_calls' where it is not associated with a value",
    ("meta_harness", "opencode", "triviaqa"):
        "cannot access local variable 'prompt_template' where it is not associated with a value",
    ("meta_harness", "pi", "aime"):
        "name 're' is not defined",
    ("modular_rsi", "pi", "bbeh"):
        "Pi reached max_turns",
}


@dataclass(frozen=True)
class CandidateFailure:
    invocation: str
    snapshot: str
    error: str
    meta_history_parent: str | None = None

    def matches(self, snapshot, document):
        return (snapshot == self.snapshot and document["status"] == "error"
                and not document["output"] and document.get("error_message") == self.error)


def verify_candidate_failure(run, manifest, receipt):
    """Require an observed isolated child error and its exact execution boundary."""
    combination = manifest["algorithm"]["name"], manifest["harness"], manifest["source"]["name"]
    error = _ERRORS.get(combination)
    if (set(receipt) != {"invocation", "result_sha256"} or manifest.get("environments")
            or not error or manifest["worker"]["type"] != "miniagent"):
        raise ValueError("Expected a sealed, isolated candidate failure")
    path = max((run / "invocations").glob("source-*"))
    if path.name != receipt["invocation"] or digest(path / "result.json") != receipt["result_sha256"]:
        raise ValueError("Candidate failure result seal changed")

    def read(file):
        return json.loads(file.read_bytes())

    inputs = read(path / "input.json")
    result = read(path / "result.json")
    process = read(path / "process.json")
    document = result["document"]
    parent = read(run / "trust/initial.json")["id"]
    state = read(run / "status.json")
    failure = CandidateFailure(path.name, inputs["snapshot_id"], error,
                               parent if combination[0] == "meta_harness" else None)
    count = 0
    if combination == ("modular_rsi", "pi", "bbeh"):
        from .provider_receipts import settled

        count = 28
        calls = [row for row in settled(run, "chat", "https://api.deepseek.com/chat/completions")
                 if row[0].startswith(path.name + "-")]
        checks = [item for item in document["messages"] if item.get("type") == "completion_check"]
        if (
            path.name != "source-000021" or manifest["target"]["max_turns"] != count
            or [row[0] for row in calls] != [f"{path.name}-{i:04d}" for i in range(1, count + 1)]
            or not checks or checks[-1]["action"] != "verify"
            or calls[-1][2]["choices"][0]["finish_reason"] != "stop"
            or not calls[-1][2]["choices"][0]["message"]["content"].strip()
        ):
            raise ValueError("The BBEH candidate did not exhaust its recorded native verification loop")
    if (state.get("error") != f"Native trajectory failed: {error}"
            or inputs["snapshot_id"] == parent or process["returncode"] or process["inference_calls"] != count
            or process["wire_errors"] or not failure.matches(inputs["snapshot_id"], document)):
        raise ValueError("Expected the witnessed child-only error at its recorded invocation")
    return failure
