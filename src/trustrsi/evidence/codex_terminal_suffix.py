"""Verify a sealed tool-free source completion across multiple official ledgers."""

from hashlib import sha256
import json
from pathlib import Path

from .invocation_prefix import settled_spend, signature
from .provenance import digest
from .provider_receipts import settled


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_terminal_suffix(source, terminal, original, reconstructed, binding, reused):
    """Return the additional settled calls and spend of a scored native source suffix."""
    from trustrsi.integrations.flashrsi.runtime.codex_archive import CodexResponseArchive
    from trustrsi.integrations.flashrsi.runtime.responses import DeepSeekResponsesProvider, validate_response

    index_path = Path(binding["path"]).resolve()
    _require(digest(index_path) == binding["sha256"], "The source suffix evidence index changed")
    index = _read(index_path)
    replacement = index["finalization"]
    result_path = reconstructed / "result.json"
    trajectory_path = reconstructed / "trajectory.json"
    scope = _read(reconstructed / "finalization-scope.json")
    _require(index["scope"] == "development_only" and index["formal"] is False
             and index["model_calls"] == 0 and index["whole_combination_passed"] is False
             and Path(index["source"]).resolve() == source and index["manifest_sha256"] == digest(source / "manifest.json")
             and Path(replacement["path"]).resolve() == reconstructed
             and replacement["result_sha256"] == digest(result_path)
             and replacement["trajectory_sha256"] == digest(trajectory_path)
             and scope["modified_fields"] == {"tool_choice": "none"},
             "The tool-free AIME source result changed")
    proof = _read(result_path)
    terminal_path = source / "invocations" / terminal
    restored = reconstructed / "invocations/source-000001"
    baseline_input = _read(terminal_path / "input.json")
    input_, process, result = (_read(restored / name) for name in ("input.json", "process.json", "result.json"))
    restore_config = {**input_["config"], "source_dir": baseline_input["config"]["source_dir"]}
    _require(proof["scope"] == "development_only" and proof["formal"] is proof["whole_combination_passed"] is False
             and proof["variant"] == "single_turn_tools_disabled" and proof["model"] == "deepseek-flash"
             and {**input_, "config": restore_config} == baseline_input and signature(input_) == result["input_sha256"]
             and _read(terminal_path / "process.json")["wire_errors"] == [{"error_type": "BudgetExceeded", "calls": reused + 1}]
             and process["returncode"] == 0 and not process["wire_errors"] and result["document"]["status"] == "finished",
             "The source suffix was not replayed in its original native snapshot")

    endpoint = DeepSeekResponsesProvider.endpoint
    calls = []
    spent = 0
    roots = {source}
    for group in index["suffix"]:
        run = Path(group["path"]).resolve()
        _require(run not in roots, "A source suffix ledger was counted twice")
        roots.add(run)
        rows = tuple(settled(run, "responses", endpoint))
        first = reused + len(calls) + 1
        last = first + len(rows) - 1
        _require(rows and [row[0] for row in rows] == [f"{terminal}-{i:04d}" for i in range(first, last + 1)]
                 and (group["first"], group["last"]) == (first, last), "Source suffix request order changed")
        charge = settled_spend(run, len(rows))
        _require(charge == group["accounted_units"], "A source suffix ledger changed its cost")
        spent += charge
        calls.extend(rows)
    length = reused + len(calls)
    _require(calls and run == reconstructed and len(rows) == 1 and index["suffix_requests"] == len(calls)
             and proof["replayed_requests"] == length - 1 and proof["attempted_live_turns"] == 1
             and process["inference_calls"] == length, "Incomplete native source suffix")

    missing = source / f"provider-responses/{terminal}-{reused + 1:04d}-native.json"
    final_path = Path(index["finalization_boundary"]["path"]).resolve()
    _require(Path(index["original_unbilled_request"]["path"]).resolve() == missing
             and index["original_unbilled_request"]["sha256"] == digest(missing)
             and index["finalization_boundary"]["sha256"] == digest(final_path) == scope["original_next_request_sha256"],
             "A source suffix request anchor changed")
    cap = original["budget"]["per_call_output"]
    archive = CodexResponseArchive(source, terminal, cap, pending_native_request=missing)
    _require(len(archive.entries) == reused + 1 and archive.entries[-1][0] == calls[0][1],
             "The suffix did not begin at the original unpaid request")
    final_request = _read(final_path)
    final_request.pop("client_metadata", None)
    final_request.update(stream=False, max_output_tokens=cap)
    final_call, decision, reply, *_ = calls[-1]
    output = [part["text"] for item in reply["output"] if item["type"] == "message"
              for part in item["content"] if part["type"] == "output_text"]
    trajectory = _read(trajectory_path)
    _require(decision["tool_choice"] == "none" and [item["type"] for item in reply["output"]] == ["message"]
             and output == [result["document"]["output"]] == [trajectory["output"]]
             and index["native_task_id"] == trajectory["task"]["task_id"]
             and index["score"] == trajectory["metrics"] == proof["score"],
             "The source answer or native score differs from its sealed proof")
    entries = [*archive.entries[:-1], *((q, a, h) for _, q, a, _, _, h in calls[:-1]),
               (final_request, None, digest(final_path))]
    for number, (_, answer, checksum) in enumerate(entries, 1):
        path = restored / f"source-000001-{number:04d}-archived.json"
        witness = _read(path)
        if answer is not None:
            validate_response(answer)
        expected = sha256(json.dumps(answer, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        _require(digest(path) == proof["witnesses"][path.name] and witness["sequence"] == number
                 and witness["source_request_id"] == f"{terminal}-{number:04d}"
                 and witness["reused_model_reply"] is (number < length)
                 and witness["response_sha256"] == expected
                 and (reused < number < length or witness["stored_request_sha256"] == checksum)
                 and witness["expected_normalized_sha256"] == witness["observed_normalized_sha256"],
                 "A native source suffix request or response witness changed")
    unmodified = {key: value for key, value in decision.items() if key != "tool_choice"}
    if "tool_choice" in final_request:
        unmodified["tool_choice"] = final_request["tool_choice"]
    archive.entries = entries
    archive.position = length - 1
    archive.invoke("responses", unmodified, request_id=final_call)
    final_witness = _read(restored / f"source-000001-{length:04d}-archived.json")
    _require(archive.witnesses[-1]["expected_normalized_sha256"] == final_witness["expected_normalized_sha256"],
             "The tool-free final request changed another native input")
    return tuple(calls), spent
