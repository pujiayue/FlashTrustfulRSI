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


def sealed_archive(container, directory):
    """Take one consistent file submission from a private disposable task container."""
    pid_mode = docker("inspect", "--format", "{{.HostConfig.PidMode}}", container).stdout.strip()
    if pid_mode not in (b"", b"private"):
        raise ValueError("File submission requires a private PID namespace")
    # PID 1 is the trusted sleep entrypoint. The sealing shell freezes all other live
    # task processes using local namespace PIDs before replacing itself with tar.
    seal = """
set -eu
for proc in /proc/[0-9]*; do
    pid=${proc##*/}
    case "$pid" in 1|"$$") continue;; esac
    kill -STOP "$pid" 2>/dev/null || test ! -d "$proc"
done
for proc in /proc/[0-9]*; do
    pid=${proc##*/}
    case "$pid" in 1|"$$") continue;; esac
    test ! -r "$proc/status" || grep -Eq '^State:[[:space:]]+[TtZX]' "$proc/status"
done
exec /bin/tar -C "$1" -cf - .
"""
    return docker("exec", container, "/bin/sh", "-c", seal, "submission", directory).stdout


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
    # MiniAgent's native prompt also refers to "shell". Both advertised names
    # run in the very same disposable task container and share the episode cap.
    schemas = {**schemas, "shell": {**schemas["task_shell"], "name": "shell"}}

    def __init__(
        self,
        name,
        task,
        *,
        instructions=None,
        label="isolated-terminal-bench",
        max_commands=24,
        submitted_directory=None,
    ):
        if instructions:
            self.system_prompt = self.claude_prompt = instructions
        self.name = name
        self.identity = {"task_id": task.task_id, "environment": label}
        self.max_commands = max_commands
        self.submitted_directory = submitted_directory
        self.records = []

    def call(self, body):
        command = body["arguments"].get("command")
        if (
            body["name"] not in self.schemas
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
        if self.submitted_directory:
            present = docker(
                "exec",
                self.name,
                "find",
                self.submitted_directory,
                "-type",
                "f",
                "-size",
                "+0c",
                "-print",
                "-quit",
            )
            reply["submission_status"] = (
                "Files present"
                if present.stdout.strip()
                else "No files submitted. Save your first deliverable in " + self.submitted_directory
            )
        self.records.append({"tool": body["name"], "command": command, **reply})
        return reply
