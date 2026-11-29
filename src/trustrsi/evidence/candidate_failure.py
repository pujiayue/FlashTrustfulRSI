"""Preserve an isolated candidate error for the native screening decision."""

from dataclasses import dataclass
import json

from .provenance import digest


_ERROR = "cannot access local variable 'assistant_calls' where it is not associated with a value"


@dataclass(frozen=True)
class CandidateFailure:
    invocation: str
    snapshot: str

    def matches(self, snapshot, document):
        return (snapshot == self.snapshot and document["status"] == "error"
                and not document["output"] and document.get("error_message") == _ERROR)


def verify_candidate_failure(run, manifest, receipt):
    """Require a specific observed DarwinX child error with no provider request."""
    if (set(receipt) != {"invocation", "result_sha256"} or manifest.get("environments")
            or (manifest["algorithm"]["name"], manifest["harness"], manifest["source"]["name"])
            != ("darwinx", "opencode", "searchqa") or manifest["worker"]["type"] != "miniagent"):
        raise ValueError("Expected a sealed, isolated DarwinX candidate failure")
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
    failure = CandidateFailure(path.name, inputs["snapshot_id"])
    if (state.get("error") != f"Native trajectory failed: {_ERROR}"
            or inputs["snapshot_id"] == parent or process["returncode"] or process["inference_calls"]
            or process["wire_errors"] or not failure.matches(inputs["snapshot_id"], document)):
        raise ValueError("Expected the witnessed child-only error before any model request")
    return failure
