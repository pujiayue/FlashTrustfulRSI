"""Run the original SWE-bench Pro verifier after submitting a bounded developer patch."""

import ast
import json
from pathlib import Path
from uuid import uuid4

from trustrsi.core.plugins import PluginSpec
from .runtime.docker_task import docker
from .runtime.library_files import LIMITS
from .runtime.library_patch import LibraryPatchEnvironment

CASES = {
    "instance_NodeBB__NodeBB-6ea3b51f128dd270281db576a1b59270d5e45db0-vnan": "e065fbc2b99f415434a79ae587e798daabce64c05e2f40c37ed130cde0c71857",
    "instance_NodeBB__NodeBB-b1f9ad5534bb3a44dab5364f659876a4b7fe34c1-vnan": "17fd0b87ab3aa744c1e4f9f505d1a85044ee0f7db5a468867406ddfdc77c9a15",
    "instance_ansible__ansible-3b823d908e8a5d17674f8c26d337d3114b7493b1-v0f01c69f1e2528b935359cfe578530722bca2c59": "e0561648760cc29360c034f750f81665f98a13bd8ef48dd0d7fc6674f5554864",
}
GRADE = """set -eu
cd /app
if test -s /submission/model.patch; then git -c safe.directory=/app apply /submission/model.patch; fi
status=0
bash /tests/test.sh || status=$?
test -s /tmp/output.json
cp /tmp/output.json /logs/verifier/native-tests.json
exit "$status"
"""


def test_counts(config, observed):
    names = {test["name"] for test in observed["tests"]}
    passed = {test["name"] for test in observed["tests"] if test["status"] == "PASSED"}
    counts = {}
    for key, name in (("fail_to_pass", "f2p"), ("pass_to_pass", "p2p")):
        required = config[key]
        if isinstance(required, str):
            required = ast.literal_eval(required)
        if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
            raise ValueError("Expected a list of named native tests")
        required = set(required)
        counts.update(
            {
                name + "_total": len(required),
                name + "_observed": len(required & names),
                name + "_passed": len(required & passed),
            }
        )
    if not counts["f2p_total"] or not counts["f2p_observed"] + counts["p2p_observed"]:
        raise ValueError("Original verifier produced no matching task test observations")
    return counts


class SWEProEnvironment(LibraryPatchEnvironment):
    benchmark = "swe_bench_pro"
    cases = CASES
    extensions = (".js", ".py")

    def collect(self, tools, config):
        before = tools.git("rev-parse", "HEAD").decode().strip()
        tools.commit_edits()
        return tools.git("diff", "--binary", before, "HEAD")

    def grade(self, task, image, art, v):
        case = Path(task.env)
        name = "trustrsi-swepro-" + uuid4().hex
        try:
            response = docker(
                "run",
                "--name",
                name,
                "--pull=never",
                *LIMITS,
                "-v",
                f"{case.resolve()}/tests:/tests:ro",
                "-v",
                f"{art}:/submission:ro",
                "-v",
                f"{v}:/logs/verifier:rw",
                "--entrypoint",
                "bash",
                image,
                "-c",
                GRADE,
                check=False,
                timeout=1200,
            )
        finally:
            docker("rm", "-f", name, check=False)
        (v / "process.log").write_bytes(response.stdout + response.stderr)
        counts = test_counts(
            json.loads((case / "tests/config.json").read_text()),
            json.loads((v / "native-tests.json").read_text()),
        )
        reward = float((v / "reward.txt").read_text().strip())
        complete = all(counts[x + "_passed"] == counts[x + "_total"] for x in ("f2p", "p2p"))
        if reward != int(complete) or response.returncode != int(not complete):
            raise RuntimeError("Native exit status, reward and named tests disagree")
        return {
            "runner": "independent original SWE-bench Pro test.sh",
            "rewards": {"reward": reward, **counts},
        }


SPEC = PluginSpec(
    "swepro-native-patch",
    "environment",
    SWEProEnvironment,
    (),
    ("T1",),
    ("S4",),
    ("frozen_task_assets", "utility_oracle"),
    scope="Three frozen developer tasks with independent original named tests",
)
