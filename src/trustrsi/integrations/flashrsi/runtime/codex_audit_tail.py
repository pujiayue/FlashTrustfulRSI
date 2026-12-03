"""Resume a frozen native Codex audit after checking each settled tool reply."""

from pathlib import Path


class CodexAuditTail:
    def __init__(self, role, inputs, archive, source, *, resume_request=None):
        self.role = role
        self.inputs = inputs
        self.archive = archive
        self.source = str(source)
        self.invocation = archive.invocation
        self.interrupted = f"{self.invocation}-{len(archive.entries):04d}"
        self.resume_request = resume_request

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries)

    @property
    def replayed(self):
        return self.archive.witnesses[:-1]

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def bind(self, output, payload, invoke):
        config = payload["config"]
        if (
            output.name != self.invocation
            or Path(config["source_dir"]).resolve() != (output.parents[1] / "seed").resolve()
            or {**payload, "config": {**config, "source_dir": self.inputs["config"]["source_dir"]}} != self.inputs
        ):
            raise ValueError("The Codex audit task or snapshot changed during replay")
        return self.archive.bind_transport(output, invoke, source=self.source, resume_request=self.resume_request)
