"""Continue the bounded Codex candidate rollout after a local reservation stop."""

from hashlib import sha256
import json
from pathlib import Path

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled

from .runtime.codex_archive import CodexResponseArchive
from .runtime.responses import DeepSeekResponsesProvider


def _read(path):
    return json.loads(path.read_bytes())


class SpreadsheetCandidateBudgetBoundary:
    invocation = "source-000001"
    unbilled_worker = None

    def __init__(self, run, manifest, extension):
        self.run = run
        original = extension.get("terminal_source", self.invocation)
        source = run / "invocations" / original
        files = tuple(source / name for name in ("input.json", "process.json", "result.json"))
        self.inputs, process, result = map(_read, files)
        self.input_size = files[0].stat().st_size
        ledger = run / "provider-responses"
        endpoint = DeepSeekResponsesProvider.endpoint
        self.settled = tuple(settled(run, "responses", endpoint))
        self.receipts = tuple(row for row in self.settled if row[0].rsplit("-", 1)[0] == original)
        position = len(self.receipts) + 1
        self.request = f"{original}-{position:04d}"
        native_path = ledger / f"{self.request}-native.json"
        prior = manifest["replayed_usage"]
        budget = manifest["budget"]
        usage = ledger_status(ledger)
        _require(
            len(self.receipts) > 0
            and original == max(p.name for p in (run / "invocations").glob("source-*"))
            and [entry[0] for entry in self.receipts] == [f"{original}-{i:04d}" for i in range(1, position)]
            and process["returncode"] == 0 and process["inference_calls"] == position
            and process["wire_errors"] == [{"error_type": "BudgetExceeded", "calls": position}]
            and result["document"]["status"] == "error" and signature(self.inputs) == result["input_sha256"]
            and digest(native_path) == extension["missing_native_request_sha256"]
            and "BudgetExceeded" in _read(run / "status.json")["error"],
            "Expected the sealed native spreadsheet candidate stopped before its next request",
        )
        archived = _read(native_path)
        _require(archived["model"] == "deepseek-flash" and archived["store"] is False,
                 "Invalid native spreadsheet request")
        native_payload = {key: value for key, value in archived.items() if key != "client_metadata"}
        native_payload.update(max_output_tokens=budget["per_call_output"], stream=False)
        encoded = json.dumps(native_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        reserve = len(encoded.encode()) + 4096
        remaining = budget["input_tokens"] - prior["input_tokens"] - usage["accounted_input"]
        requests_left = budget["requests"] - prior["requests"] - len(usage["calls"])
        input_stop = reserve > remaining >= 0 and requests_left > 0
        request_stop = reserve <= remaining and requests_left == 0
        resource = extension.get("limiting_resource", "input_tokens")
        _require(
            ((resource == "input_tokens" and input_stop) or (resource == "requests" and request_stop))
            and usage["accounted_output"] + budget["per_call_output"] <= budget["output_tokens"] - prior["output_tokens"],
            "The missing candidate call must fail only on the recorded local allowance",
        )
        self.archive = CodexResponseArchive(run, original, budget["per_call_output"],
                                          pending_native_request=native_path)
        self.started = False
        self.proof = {
            "source": str(run), "request_id": self.request, "prior_responses": len(self.receipts),
            "input_reservation": reserve, "remaining_input_allowance": remaining,
            "remaining_request_allowance": requests_left, "limiting_resource": resource,
            "request_transport_sha256": sha256((endpoint + "\0" + encoded).encode()).hexdigest(),
            "files": {str(path.relative_to(run)): digest(path) for path in (*files, native_path)},
        }

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def bind(self, output, payload, invoke):
        config = dict(payload["config"])
        config["source_dir"] = self.inputs["config"]["source_dir"]
        if (Path(payload["config"]["source_dir"]).resolve() != (output.parents[1] / "seed").resolve()
                or {**payload, "config": config} != self.inputs):
            raise ValueError("Spreadsheet candidate replay changed the task, snapshot, or role")
        self.started = True
        # The container writes the same checked payload to its own request.json.
        sizes = ((output / "input.json").stat().st_size, self.input_size)
        return self.archive.bind_transport(output, invoke, source=self.proof["source"], native_input_sizes=sizes,
                                           runtime_invocation=self.invocation)

    def verified_reused_calls(self, folder):
        """Recover the settled prefix of a later graded rollout without recounting its usage."""
        if folder.name != self.invocation:
            raise ValueError("The graded rollout did not start at the previous spreadsheet candidate")
        paths = sorted(folder.glob("*-archived.json"))
        if len(paths) != len(self.archive.entries):
            raise ValueError("Missing complete carried spreadsheet Responses prefix")
        for turn, (path, (_, response, checksum)) in enumerate(zip(paths, self.archive.entries, strict=True), 1):
            witness = _read(path)
            canonical = json.dumps(response, sort_keys=True, ensure_ascii=False).encode()
            replayed = f"{folder.name}-{turn:04d}"
            original = f"{self.archive.invocation}-{turn:04d}"
            if (
                path.name != f"{replayed}-archived.json"
                or witness.get("source_request_id", replayed) != original
                or Path(witness["source"]).resolve() != self.run
                or witness["sequence"] != turn or witness["stored_request_sha256"] != checksum
                or witness["reused_model_reply"] is not (response is not None)
                or witness["response_sha256"] != sha256(canonical).hexdigest()
                or witness["expected_normalized_sha256"] != witness["observed_normalized_sha256"]
            ):
                raise ValueError("Spreadsheet Responses replay changed a carried request")
        return tuple((f"{folder.name}-{turn:04d}", *row[1:]) for turn, row in enumerate(self.receipts, 1))


def _require(condition, message):
    if not condition:
        raise ValueError(message)
