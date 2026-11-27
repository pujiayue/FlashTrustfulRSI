"""Verify a terminal run's ordered source and worker calls before native evolution continues."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from trustrsi.evidence.provenance import digest
from .editor_tail import extend_prefix, reference_aliases, relocate
from trustrsi.provider import write_json


def signature(payload):
    return sha256(
        json.dumps(payload, sort_keys=True, default=dict).encode()
    ).hexdigest()


class InvocationPrefix:
    """Reuse stateless, successful executions in their original role and order."""

    def __init__(self, binding, recipe, image, upstream):
        from trustrsi.deepseek_debug import ledger_status

        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        if digest(manifest) != binding["manifest_sha256"]:
            raise ValueError("Source manifest changed")
        old = json.loads(manifest.read_bytes())
        state = json.loads((self.source / "status.json").read_bytes())
        if (
            state["status"] != "failed"
            or old["model"] != "deepseek-flash"
            or old["runs_formal_eval"]
            or old["upstream_commit"] != upstream
            or old["image"] != image
            or old.get("environments")
            or old.get("resume_from")
            or old.get("invocation_prefix")
            or (self.source / "trust/selection.json").exists()
        ):
            raise ValueError(
                "Expected a terminal stateless development run interrupted before selection"
            )
        for key in (
            "algorithm",
            "source",
            "audits",
            "data_sha256",
            "audit_schedule",
            "target",
            "harness",
            "model",
            "worker",
            "controlled_instruction",
            "budget",
            "evaluators",
            "environments",
        ):
            if old.get(key) != recipe.get(key):
                raise ValueError(f"Continuation changed {key}")
        final_only = (old["algorithm"]["name"], old["harness"]) == ("adas", "miniagent")
        if not final_only and (
            old["algorithm"]["name"] != "modular_rsi"
            or old["harness"]
            not in (
                "pi",
                "hermes",
                "openclaw",
                "opencode",
            )
        ):
            raise ValueError("Unsupported invocation prefix for this native recipe")
        ledger = ledger_status(self.source / "provider-chat")
        if (
            ledger["model"] != "deepseek-flash"
            or ledger["endpoint"] != "https://api.deepseek.com/chat/completions"
            or not ledger["calls"]
            or any(c["state"] != "success" for c in ledger["calls"])
        ):
            raise ValueError("Original official requests must all be settled")
        calls = Counter(c["call_id"].rsplit("-", 1)[0] for c in ledger["calls"])
        self.original_error = state.get("error", "")
        self.pending = {}
        self.used = set()
        grouped = Counter()
        for path in sorted((self.source / "invocations").iterdir()):
            role, _, number = path.name.partition("-")
            grouped[role] += 1
            if role not in ("source", "worker") or number != f"{grouped[role]:06d}":
                raise ValueError("Unexpected or incomplete invocation sequence")
            proc = json.loads((path / "process.json").read_bytes())
            if (
                proc["returncode"]
                or proc.get("wire_errors")
                or not calls[path.name]
                or proc["inference_calls"] != calls.pop(path.name)
            ):
                raise ValueError(f"Incomplete provider evidence for {path.name}")
            self.pending[path.name] = {
                f: digest(path / f)
                for f in ("input.json", "result.json", "process.json")
            }
        if calls or not self.pending:
            raise ValueError("Unmatched original call receipts")

        self.original_names = frozenset(self.pending)
        self.extra, self.tails = {}, {}
        self.restored_turns = set()
        self.history = self.source
        self.image, self.upstream = image, upstream
        if final_only:
            from .final_answer import EditorFinalAnswer
            terminal = f"worker-{grouped['worker']:06d}"
            count = sum(
                c["call_id"].startswith(terminal + "-") for c in ledger["calls"]
            )
            self.tails[terminal] = EditorFinalAnswer(self.source, terminal, count)
        if binding.get("extension"):
            extend_prefix(self, binding["extension"], recipe)

    @property
    def replaying_original(self):
        return not self.original_names.isdisjoint(self.pending)

    def original_editor_instruction(self, name):
        if name not in self.pending:
            from trustrsi.legacy.native_entry import EDIT_LIMITS
            return EDIT_LIMITS
        origin = self.extra.get(name, self.source)
        path = origin / "invocations" / name / "input.json"
        if digest(path) != self.pending[name]["input.json"]:
            raise ValueError("Editor input changed")
        return json.loads(path.read_bytes()).get("editor_constraints")

    def verify_history(self, trust):
        """The original events must form an exact prefix of the new native history."""
        if self.pending:
            raise ValueError("Unconsumed source execution receipts")
        original = self.history / "trust/events.json"
        received = json.loads(original.read_bytes())
        current = json.loads((trust / "events.json").read_bytes())
        if not received or current[: len(received)] != received:
            raise ValueError("Native history diverged from the recorded source events")
        write_json(
            trust / "continued-prefix.json",
            {
                "source": str(self.source),
                "original_events_sha256": digest(original),
                "replayed_events": len(received),
                "reused_invocations": len(self.used),
            },
        )

    def original_location(self, name):
        origin = self.extra.get(name, self.source)
        return origin, origin / "invocations" / name

    def take(self, output, payload):
        """Return an authenticated native document or allow a genuinely new call."""
        if output.name in self.used or output.name in self.restored_turns:
            raise ValueError(f"Repeated original invocation: {output.name}")
        hashes = self.pending.get(output.name)
        if hashes is None:
            if self.pending:
                raise ValueError(
                    f"Native execution diverged before the prefix ended at {output.name}"
                )
            return None
        origin, original = self.original_location(output.name)
        if any(digest(original / f) != checksum for f, checksum in hashes.items()):
            raise ValueError(
                f"Original invocation changed during replay: {output.name}"
            )
        source_input = json.loads((original / "input.json").read_bytes())
        result = json.loads((original / "result.json").read_bytes())
        if signature(source_input) != result["input_sha256"]:
            raise ValueError("Original result does not match its request")
        # Native sessions create their seed under their own output directory.
        # Snapshot ID and edit inputs remain part of the exact input comparison.
        role_dir = "worker-seed" if output.name.startswith("worker-") else "seed"
        if (
            Path(source_input["config"]["source_dir"]).resolve() != origin / role_dir
            or Path(payload["config"]["source_dir"]).resolve()
            != output.parents[1] / role_dir
        ):
            raise ValueError("Unexpected native seed location")
        compare = {
            **payload,
            "config": {
                **payload["config"],
                "source_dir": source_input["config"]["source_dir"],
            },
        }
        aliases = {}
        if payload.get("editing") and source_input["prompt"] != payload["prompt"]:
            aliases = reference_aliases(source_input["prompt"], payload["prompt"])
            source_input["prompt"] = relocate(source_input["prompt"], aliases)
            source_input["edit_inputs"] = {
                relocate(k, aliases): v for k, v in source_input["edit_inputs"].items()
            }
        if signature(compare) != signature(source_input):
            fields = sorted(
                k
                for k in set(compare) | set(source_input)
                if compare.get(k) != source_input.get(k)
            )
            raise ValueError(f"Original {output.name} inputs differ in {fields}")
        document = result["document"]
        if output.name in self.tails:
            if len(self.pending) != 1:
                raise ValueError("Unexpected execution after the interrupted editor")
            self.tails[output.name].aliases = aliases
            self.restored_turns.add(output.name)
            del self.pending[output.name]
            return None
        if aliases:
            document = {
                **document,
                "edited_files": {
                    relocate(k, aliases): v for k, v in document["edited_files"].items()
                },
            }

        if document.get(
            "status", document.get("native_result", {}).get("stop_reason")
        ) not in ("finished", "completed"):
            raise ValueError("Original execution did not finish")
        write_json(output / "input.json", payload)
        write_json(
            output / "result.json",
            {"input_sha256": signature(payload), "document": document},
        )
        write_json(
            output / "reused.json",
            {"source": str(original), "hashes": hashes, "new_model_calls": 0},
        )
        self.used.add(output.name)
        del self.pending[output.name]
        return document
