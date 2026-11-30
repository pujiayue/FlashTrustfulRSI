"""Keep a native BFCL seed and candidate when ADAS reflection hits a 402."""

from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.worker_balance import FirstWorkerBalanceBoundary
from trustrsi.provider import write_json

from .bfcl_digest import _BFCLSourceEpisodes
from .bfcl_receipts import _read, _require


class BFCLWorkerBalancePrefix(InvocationPrefix):
    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        old = _read(manifest)
        _require(
            set(binding) == {"directory", "manifest_sha256", "bfcl_worker_balance_prefix"}
            and digest(manifest) == binding["manifest_sha256"]
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            == ("bfcl", "adas", "openclaw")
            and old["scope"] == "development_only" and not old["formal_data_used"]
            and old["worker"]["type"] == "miniagent",
            "Expected the sealed ADAS × OpenClaw BFCL development run",
        )
        terminal = "worker-000002"
        reflection = _read(source / "invocations" / terminal / "input.json")
        _require(reflection["prompt"].startswith("[ADAS: reflect]"),
                 "BFCL worker interruption must be the first request of reflection")
        self.boundary = FirstWorkerBalanceBoundary(source, terminal)
        self.episodes = _BFCLSourceEpisodes(
            source, old, trace_labels=("seed",), rejection=self.boundary.balance_rejected_call,
            rejected_state="http_error",
        )
        super().__init__(binding, recipe, image, upstream, archived_source=self.episodes,
                         terminal_worker=(terminal, self.boundary))
        self.worker_proof = self._completed_proposal()
        events = _read(source / "trust/events.json")
        _require(
            [(event["kind"], event["native_sequence"]) for event in events]
            == [("seed", 1), ("worker", 2), ("worker", 3)] and len(self.episodes.proofs) == 1,
            "The rejected BFCL reflection did not follow a regraded seed and a native proposal",
        )
        self.history_event_count = len(events) - 1

    def _completed_proposal(self):
        name = "worker-000001"
        invocation = self.source / "invocations" / name
        paths = tuple(invocation / filename for filename in ("input.json", "process.json", "result.json"))
        inputs, process, result = map(_read, paths)
        calls = [row for row in self.episodes.inference if row[0].startswith(name + "-")]
        native = result["document"]["native_result"]
        _require(
            inputs["prompt"].startswith("[ADAS: propose]") and inputs["editing"]
            and process["returncode"] == 0 and process["inference_calls"] == len(calls) > 0
            and [row[0] for row in calls] == [f"{name}-{index:04d}" for index in range(1, len(calls) + 1)]
            and native["stop_reason"] == "completed" and result["input_sha256"] == signature(inputs),
            "Expected a complete ADAS proposal with all original provider replies",
        )
        choice, = calls[-1][2]["choices"]
        _require(choice["finish_reason"] == "stop" and not choice["message"].get("tool_calls")
                 and choice["message"]["content"] == native["answer"],
                 "The archived ADAS proposal differs from the settled model response")
        return {"requests": len(calls), "files": {str(path.relative_to(self.source)): digest(path) for path in paths}}

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.episodes.bind(runtime)

    def verify_history(self, trust):
        _require(not self.episodes.ready and self.boundary.dispatched,
                 "The BFCL seed and missing worker request were not consumed")
        super().verify_history(trust)
        write_json(trust / "continued-bfcl-worker.json", {
            "source": str(self.source), "seed": self.episodes.proofs, "proposal": self.worker_proof,
            "reflection": self.boundary.proof,
        })
