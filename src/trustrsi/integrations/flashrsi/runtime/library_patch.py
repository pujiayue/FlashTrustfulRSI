"""Freeze a Harbor library task, seal its submitted patch and independently score it."""

from abc import ABC, abstractmethod
import asyncio
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import tomllib
from uuid import uuid4

from .docker_task import docker
from .library_files import SourceFiles, checkout
from .tools import run_with_tools
from .validation import CandidateExecutionFailure


class LibraryPatchEnvironment(ABC):
    extensions = (".go", ".js", ".ts", ".mjs")

    def __init__(self, services):
        self.task_environments = tuple(
            t.env
            for b in services.native_benchmarks
            if b.name == self.benchmark
            for t in b._tasks_by_id.values()
        )
        self.images = services.config["image_ids"]
        self.root = Path(services.directory) / f"environment-{self.benchmark}"
        self.tasks = {}

    def prepare(self, tasks):
        from harbor.models.task.task import Task as HarborTask

        for task in tasks:
            path = Path(task.env)
            cfg = tomllib.loads((path / "task.toml").read_text())
            if (
                path.name not in self.cases
                or HarborTask(task_dir=path).checksum != self.cases[path.name]
                or task.metadata["task_checksum"] != self.cases[path.name]
            ):
                raise ValueError("Unknown or modified library development task")
            image = (
                docker("image", "inspect", "--format", "{{.Id}}", cfg["environment"]["docker_image"])
                .stdout.decode()
                .strip()
            )
            if image != self.images.get(path.name):
                raise ValueError("Pinned task image changed")
            self.tasks[task.task_id] = task, cfg, image
        return {"tasks": list(self.tasks), "scorer": "original tests/test.sh", "model_calls": 0}

    async def run(self, agent, task):
        frozen, cfg, image = self.tasks[task.task_id]
        if task != frozen:
            raise ValueError("Frozen library task changed")
        with checkout(image) as c:
            tools = SourceFiles(c, task, self.extensions)
            self.prepare_checkout(tools)
            try:
                row = await run_with_tools(agent, task.question, tools)
            except CandidateExecutionFailure as error:
                # The native Harbor grader already assigns reward=0 to an
                # error trajectory. Keep that evidence for the next native
                # evolution step; no submission or verifier success is forged.
                return error.trajectory
            if row.status != "finished":
                raise ValueError("Library task target did not finish")
            patch = self.collect(tools, cfg)
            if len(patch) > 512 * 1024:
                raise ValueError("Native patch exceeds the development bound")
        out = (self.root / uuid4().hex).resolve()
        art = out / "artifacts"
        v = out / "verifier"
        art.mkdir(parents=True)
        v.mkdir()
        (art / "model.patch").write_bytes(patch)
        detail = await asyncio.to_thread(self.grade, task, image, art, v)
        event = {
            "type": "HarborVerifier",
            **detail,
            "task_id": task.task_id,
            "task_checksum": task.metadata["task_checksum"],
            "snapshot_id": agent.snapshot.id,
            "image_id": image,
            "submitted_patch_bytes": len(patch),
            "submission_sha256": sha256(patch).hexdigest(),
            "verifier_directory": str(v),
            "operations": tools.operations,
        }
        return replace(row, messages=(*row.messages, event))

    def prepare_checkout(self, tools):
        """Allow the benchmark to record its clean starting workspace."""

    @abstractmethod
    def collect(self, tools, config):
        """Return the patch made by the native agent."""

    @abstractmethod
    def grade(self, task, image, artifacts, logs):
        """Run the task's original verifier and return its measured results."""
