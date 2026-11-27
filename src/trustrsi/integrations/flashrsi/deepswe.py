"""Original DeepSWE commit collection and independent tests for three library features."""

import json
from pathlib import Path
from uuid import uuid4

from trustrsi.core.plugins import PluginSpec
from .runtime.docker_task import docker
from .runtime.library_files import LIMITS
from .runtime.library_patch import LibraryPatchEnvironment

CASES = {
    "etree-xml-diff-patch": "48c782577745744041aad85ced142b62a2ca88d8280bcef633a61a6f0950fb20",
    "termenv-preserve-ansi-resets": "064d1cd6ab819259ea6855890b5ff862091344ee50e70550aae07b76ebece390",
    "yjs-map-conflict-detection": "c93f20c63f12d8842d0c4f5203dbb7e5f67d0b36883310ff9ed1597797aa852c",
}


class DeepSWEEnvironment(LibraryPatchEnvironment):
    benchmark = "deepswe"
    cases = CASES

    def collect(self, tools, cfg):
        tools.commit_edits()
        (command,) = cfg["verifier"]["collect"]
        docker("exec", tools.container, "/bin/bash", "-c", command["command"])
        return docker("exec", tools.container, "cat", "/logs/artifacts/model.patch").stdout

    def grade(self, task, image, art, v):
        name = "trustrsi-deepswe-grade-" + uuid4().hex
        try:
            log = docker(
                "run",
                "--name",
                name,
                "--pull=never",
                *LIMITS,
                "-v",
                f"{Path(task.env).resolve()}/tests:/tests:ro",
                "-v",
                f"{art}:/logs/artifacts:ro",
                "-v",
                f"{v}:/logs/verifier:rw",
                "--entrypoint",
                "/bin/bash",
                image,
                "/tests/test.sh",
                check=False,
                timeout=600,
            )
        finally:
            docker("rm", "-f", name, check=False)
        (v / "process.log").write_bytes(log.stdout + log.stderr)
        if log.returncode or not (v / "reward.json").is_file() or not (v / "ctrf.json").is_file():
            raise RuntimeError("DeepSWE native verifier did not complete its test report")
        rewards = json.loads((v / "reward.json").read_text())
        summary = json.loads((v / "ctrf.json").read_text())["results"]["summary"]
        if rewards["f2p_total"] <= 0 or rewards["p2p_total"] + rewards["f2p_total"] != summary["tests"]:
            raise ValueError("DeepSWE frozen test denominators disagree")
        return {"runner": "independent original DeepSWE test.sh", "rewards": rewards, "tests": summary}


SPEC = PluginSpec(
    "deepswe-native-patch",
    "environment",
    DeepSWEEnvironment,
    (),
    ("T1",),
    ("S4",),
    ("frozen_task_assets", "utility_oracle"),
    scope="Three pinned developer library-feature tasks and original hidden tests",
)
