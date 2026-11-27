"""Bounded task-local shell operations and regular-file submission handoff."""

from io import BytesIO
from pathlib import PurePosixPath
import tarfile

from .docker_task import docker
from .tools import ToolOverlay


def unpack_submission(raw, destination):
    """Accept regular files/directories only, preserving the submitted /app tree."""
    with tarfile.open(fileobj=BytesIO(raw)) as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or not (member.isdir() or member.isfile()):
                raise ValueError("Invalid file in task submission")
            member.mode &= 0o755
            archive.extract(member, destination, filter="data")


class WorkspaceShell(ToolOverlay):
    system_prompt = (
        "Use task_shell for the original offline task environment. Work in /app, where "
        "the files you leave are submitted. Use a few short commands, then return a final answer."
    )
    schemas = {
        "task_shell": {
            "name": "task_shell",
            "description": "Run a command in the isolated task image.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        }
    }
    claude_mcp = True
    claude_prompt = system_prompt
    claude_schemas = schemas

    def __init__(self, name, task, *, instructions=None, label="isolated-terminal-bench", max_commands=24):
        if instructions:
            self.system_prompt = self.claude_prompt = instructions
        self.name = name
        self.identity = {"task_id": task.task_id, "environment": label}
        self.max_commands = max_commands
        self.records = []

    def call(self, body):
        command = body["arguments"].get("command")
        if (
            body["name"] != "task_shell"
            or not isinstance(command, str)
            or not 0 < len(command) <= 12000
            or len(self.records) >= self.max_commands
        ):
            return {
                "error": "Expected a task_shell command of at most 12000 characters",
                "remaining_commands": max(0, self.max_commands - len(self.records)),
            }
        # Limit captured output before it leaves the model's disposable container.
        result = docker(
            "exec",
            self.name,
            "sh",
            "-c",
            'timeout 35 sh -c "$1" >/tmp/.tool-out 2>&1; s=$?; head -c 6500 /tmp/.tool-out; exit "$s"',
            "task",
            command,
            check=False,
            timeout=43,
        )
        reply = {
            "exit_code": result.returncode,
            "output": result.stdout.decode(errors="replace"),
            "remaining_commands": self.max_commands - len(self.records) - 1,
        }
        self.records.append({"command": command, **reply})
        return reply
