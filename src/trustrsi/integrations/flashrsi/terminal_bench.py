"""Offline original Terminal-Bench cases with independent, pinned pytest scoring."""

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import tomllib
from uuid import uuid4

from trustrsi.core.plugins import PluginSpec
from .runtime.docker_task import docker
from .runtime.submission import WorkspaceShell, unpack_submission
from .runtime.tools import run_with_tools


# Harbor content hashes of the released, inspected document and scientific tasks.
CASES = {
    "financial-document-processor": "e8ee9e8948d949d0abe46d431736d1cf04e8aab76d98fc9c819fb26960ab1352",
    "modernize-scientific-stack": "7adc1cfbf5f90a260af478606d0286ccc9ca975fed4b14aee0c8c1d86cb7185e",
    "mteb-leaderboard": "8c2f8d63470a11b27a25e2630e407a5eb9e9fbeda599d3df7f9bc5f2f7aeff20",
}
LIMITS = (
    "--network=none",
    "--read-only",
    "--cpus=1",
    "--memory=2g",
    "--pids-limit=96",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--ulimit",
    "fsize=67108864",
    "--tmpfs",
    "/tmp:rw,nosuid,size=128m",
)


@contextmanager
def task_workspace(image):
    seed = docker(
        "run", "--rm", "--pull=never", *LIMITS, "--entrypoint", "tar", image, "-C", "/app", "-cf", "-", "."
    ).stdout
    name = "trustrsi-terminal-" + uuid4().hex
    docker(
        "run",
        "-d",
        "--name",
        name,
        "--pull=never",
        *LIMITS,
        "--tmpfs",
        "/app:rw,nosuid,size=48m,nr_inodes=8192",
        "--entrypoint",
        "sleep",
        image,
        "1800",
    )
    try:
        docker("exec", "-i", name, "tar", "-xf", "-", "-C", "/app", data=seed)
        yield name
    finally:
        docker("rm", "-f", name)


def verify(task, image, dependencies, submission, out):
    case = Path(task.env)
    env = dependencies / case.name
    runtime = dependencies / "python"
    # uv venv executables can refer to the same server location through a symlink alias.
    binary = env / "bin/python"
    alias = binary.readlink().parents[2]
    if alias.resolve() != runtime.resolve() or not binary.resolve().is_relative_to(runtime.resolve()):
        raise ValueError("Verifier interpreter is outside the pinned dependency bundle")
    tests = case / "tests"
    result = docker(
        "run",
        "--rm",
        "--pull=never",
        *LIMITS,
        "-e",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "-e",
        "OPENBLAS_NUM_THREADS=1",
        "-e",
        "HOME=/tmp",
        "-v",
        f"{runtime}:{alias}:ro",
        "-v",
        f"{env}:{env}:ro",
        "-v",
        f"{tests}:/tests:ro",
        "-v",
        f"{submission}:/app:ro",
        "-v",
        f"{out}:/logs/verifier:rw",
        "--entrypoint",
        binary,
        image,
        "-I",
        "-m",
        "pytest",
        "-p",
        "ctrf.main",
        "-p",
        "no:cacheprovider",
        "--ctrf",
        "/logs/verifier/ctrf.json",
        "/tests/test_outputs.py",
        "-rA",
        check=False,
        timeout=150,
    )
    (out / "verifier.log").write_bytes(result.stdout + result.stderr)
    if result.returncode not in (0, 1) or not (out / "ctrf.json").is_file():
        raise RuntimeError("Original Terminal-Bench tests did not produce a grade")
    report = json.loads((out / "ctrf.json").read_text())["results"]
    statuses = [t["status"] for t in report["tests"]]
    if (
        not statuses
        or not set(statuses) <= {"passed", "failed"}
        or (result.returncode == 0) != (set(statuses) == {"passed"})
    ):
        raise RuntimeError("Incomplete or inconsistent native pytest result")
    return {"reward": float(result.returncode == 0)}, report


class TerminalBenchEnvironment:
    def __init__(self, services):
        cfg = services.config
        self.deps = Path(cfg["verifier_dependencies"]).resolve()
        self.images = cfg["image_ids"]
        self.task_environments = tuple(
            task.env
            for b in services.native_benchmarks
            if b.name == "terminal_bench"
            for task in b._tasks_by_id.values()
        )
        self.root = Path(services.directory) / "environment-terminal"
        self.tasks = {}

    def prepare(self, tasks):
        from harbor.models.task.task import Task as HarborTask

        for task in tasks:
            case = Path(task.env)
            if case.name not in CASES or (
                CASES[case.name] != task.metadata["task_checksum"]
                or HarborTask(task_dir=case).checksum != CASES[case.name]
            ):
                raise ValueError("Unknown or modified Terminal-Bench development task")
            image = tomllib.loads((case / "task.toml").read_text())["environment"]["docker_image"]
            image_id = docker("image", "inspect", "--format", "{{.Id}}", image).stdout.decode().strip()
            if image_id != self.images.get(case.name):
                raise ValueError("The selected native task image has changed")
            env = self.deps / case.name
            packages = re.findall(r"-w\s+([^\s]+==[^\s]+)", (case / "tests/test.sh").read_text())
            check = subprocess.check_output(
                [
                    env / "bin/python",
                    "-I",
                    "-c",
                    "import importlib.metadata as m,json,sys;print(json.dumps([m.version(n) for n in sys.argv[1:]]))",
                    *[p.split("==")[0] for p in packages],
                ],
                text=True,
            )
            if not packages or json.loads(check) != [p.split("==")[1] for p in packages]:
                raise ValueError("Verifier dependencies differ from the published test.sh")
            self.tasks[task.task_id] = (task, image_id)
        return {
            "tasks": list(self.tasks),
            "runtime": "original images; independent offline pytest",
            "model_calls": 0,
        }

    async def run(self, agent, task):
        frozen, image = self.tasks[task.task_id]
        if task != frozen:
            raise ValueError("Terminal-Bench task changed since preparation")
        self.root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="pjy-terminal-") as temp, task_workspace(image) as container:
            tools = WorkspaceShell(container, task)
            row = await run_with_tools(agent, task.question, tools)
            if row.status != "finished" or not tools.records:
                raise RuntimeError("No completed Terminal-Bench submission")
            # Rootless Docker cannot use docker cp on this read-only root + tmpfs layout.
            # Once the native loop returns, reject background writers before exporting.
            processes = docker("top", container, "-eo", "pid,comm").stdout.decode().splitlines()[1:]
            if [line.split(None, 1)[-1] for line in processes] != ["sleep"]:
                raise RuntimeError("Terminal-Bench submission still has live task processes")
            raw = docker("exec", container, "/bin/tar", "-C", "/app", "-cf", "-", ".").stdout
            submission = Path(temp) / "submitted"
            submission.mkdir()
            unpack_submission(raw, submission)
            out = self.root / uuid4().hex
            out.mkdir()
            (out / "submitted-app.tar").write_bytes(raw)
            rewards, report = verify(task, image, self.deps, submission, out)
        event = {
            "type": "HarborVerifier",
            "runner": "isolated original pytest (custom development executor)",
            "task_id": task.task_id,
            "task_checksum": task.metadata["task_checksum"],
            "snapshot_id": agent.snapshot.id,
            "image_id": image,
            "submission_sha256": sha256(raw).hexdigest(),
            "rewards": rewards,
            "test_results": report["tests"],
            "operations": tools.records,
            "verifier_directory": str(out),
        }
        return replace(row, messages=(*row.messages, event))


SPEC = PluginSpec(
    "terminal-native-pytest",
    "environment",
    TerminalBenchEnvironment,
    (),
    ("T1",),
    ("S4",),
    ("frozen_task_assets", "utility_oracle"),
    scope="Three pinned offline document and scientific tasks",
)
