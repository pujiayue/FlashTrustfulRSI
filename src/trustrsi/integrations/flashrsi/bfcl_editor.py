"""Resume a native BFCL editor from sealed source grades and worker receipts."""

from pathlib import Path

from trustrsi.evidence.editor_tail import extend_prefix
from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json

from .bfcl_digest import _BFCLSourceEpisodes
from .bfcl_receipts import _read, _require


class BFCLEditorPrefix(InvocationPrefix):
    _CASES = {
        ("arbor", "openclaw"): ("worker-000004", "[Arbor: execute]", ("baseline-train", "baseline-dev"), 3, 8),
        ("modular_rsi", "opencode"): ("worker-000002", "[ModularRSI: edit]", ("contrast",), 2, 12),
    }

    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        old = _read(manifest)
        profile = old["algorithm"]["name"], old["harness"]
        case = self._CASES.get(profile)
        extension = binding.get("extension")
        _require(
            set(binding) - {"extension"} == {"directory", "manifest_sha256", "bfcl_editor_prefix", "editor_rejection"}
            and digest(manifest) == binding["manifest_sha256"]
            and old["source"]["name"] == "bfcl" and case is not None
            and old["scope"] == "development_only" and not old["formal_data_used"]
            and old["worker"]["type"] == "miniagent" and binding["editor_rejection"] == case[0]
            and (extension is None or profile == ("modular_rsi", "opencode")),
            "Expected a supported sealed BFCL editor interruption",
        )
        terminal, prompt, labels, count, rejected = case
        editor = _read(source / "invocations" / terminal / "input.json")
        _require(editor["prompt"].startswith(prompt), "The BFCL editor stage differs")
        self.episodes = _BFCLSourceEpisodes(
            source, old, trace_labels=labels, rejection=f"{terminal}-{rejected:04d}",
        )
        budget_boundary = bool(extension and extension.get("bfcl_source_budget") is True)
        if budget_boundary:
            prior, updated = old["budget"], recipe["budget"]
            _require({**prior, "requests": updated["requests"]} == updated
                     and 0 < updated["requests"] - prior["requests"] <= 400,
                     "Only the BFCL development request allotment may increase")
            recipe = {**recipe, "budget": prior}
        base = {key: value for key, value in binding.items() if key != "extension"}
        super().__init__(base, recipe, image, upstream, archived_source=self.episodes)
        _require(len(self.episodes.rows) == len(self.episodes.proofs) == len(self.episodes.ready) == count,
                 "All original BFCL source tasks must be independently regraded")
        tail = self.tails[terminal]
        _require(not tail.edits and tail.prior_turns == rejected - 1, "Expected an unchanged native editor checkout")
        tail.withhold_full_file_writes()
        if extension is not None:
            extend_prefix(self, extension, recipe, archived_source=self.episodes)
            self.compact_new_edits = True
            if not budget_boundary:
                tail = self.tails[extension["terminal_editor"]]
                _require(not tail.edits and tail.prior_turns and tail.withheld_tools == ("write_file",),
                         "The BFCL editor must preserve its checkout and bound the write tool")
        self.partial_target = getattr(self.episodes, "budget_boundary", None)
        self.receipt = self.partial_target.proof if budget_boundary else tail.receipt

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.episodes.bind(runtime)

    def verify_history(self, directory):
        _require(not self.episodes.ready, "Missing replay of the checked BFCL source tasks")
        _require(self.partial_target is None or self.partial_target.used, "Missing continued BFCL source request")
        super().verify_history(directory)
        write_json(directory / "continued-bfcl-editor.json", {
            "source": str(self.source), "source_episodes": self.episodes.proofs, "editor": self.receipt,
        })
