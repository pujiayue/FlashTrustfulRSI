"""Resume a native BFCL editor from sealed source grades and worker receipts."""

from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json

from .bfcl_digest import _BFCLSourceEpisodes
from .bfcl_receipts import _read, _require


class BFCLEditorPrefix(InvocationPrefix):
    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding["directory"]).resolve()
        manifest = source / "manifest.json"
        old = _read(manifest)
        terminal = binding["editor_rejection"]
        _require(
            set(binding) == {"directory", "manifest_sha256", "bfcl_editor_prefix", "editor_rejection"}
            and digest(manifest) == binding["manifest_sha256"]
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"]) == ("bfcl", "arbor", "openclaw")
            and old["scope"] == "development_only" and not old["formal_data_used"]
            and old["worker"]["type"] == "miniagent" and terminal == "worker-000004",
            "Expected the sealed Arbor editor interruption on BFCL",
        )
        editor = _read(source / "invocations" / terminal / "input.json")
        _require(editor["prompt"].startswith("[Arbor: execute]"), "Expected a native Arbor executor call")
        self.episodes = _BFCLSourceEpisodes(
            source, old, trace_labels=("baseline-train", "baseline-dev"), rejection=f"{terminal}-0008",
        )
        super().__init__(binding, recipe, image, upstream, archived_source=self.episodes)
        _require(len(self.episodes.proofs) == len(self.episodes.rows) == 3,
                 "All three original BFCL baseline tasks must be independently regraded")
        tail = self.tails[terminal]
        _require(not tail.edits and tail.prior_turns == 7, "Expected an unchanged native editor checkout")
        tail.withhold_full_file_writes()
        self.receipt = tail.receipt

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.episodes.bind(runtime)

    def verify_history(self, directory):
        _require(not self.episodes.ready, "Missing replay of the checked BFCL source tasks")
        super().verify_history(directory)
        write_json(directory / "continued-bfcl-editor.json", {
            "source": str(self.source), "source_episodes": self.episodes.proofs, "editor": self.receipt,
        })
