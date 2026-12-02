"""Constrained editing of library source in a disposable Git checkout."""

from contextlib import contextmanager
from hashlib import sha256
import json
import logging
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from .docker_task import docker
from .tools import ToolOverlay

LIMITS = (
    "--network=none",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--memory=4g",
    "--cpus=1.5",
    "--pids-limit=180",
    "--ulimit",
    "fsize=536870912",
)


@contextmanager
def checkout(image, *mounts):
    name = "trustrsi-library-" + uuid4().hex
    # Docker may create a container before its start request times out. A private
    # CID file proves which container this attempt owns, including that case.
    # Never remove by name after a failed create (the name could already exist).
    with TemporaryDirectory(prefix="trustrsi-library-owner-") as directory:
        cidfile = Path(directory) / "container.id"
        failed = False
        try:
            docker("run", "-d", "--name", name, "--cidfile", cidfile,
                   "--pull=never", *LIMITS, *mounts, "--entrypoint", "sleep", image, "1800", timeout=180)
            if not cidfile.is_file():
                raise RuntimeError("Docker did not record checkout ownership; refusing to use the container")
            yield name
        except BaseException:
            failed = True
            raise
        finally:
            if cidfile.exists():
                container = cidfile.read_text().strip()
                if not re.fullmatch(r"[0-9a-f]{64}", container):
                    error = ValueError("Invalid private checkout container ID; refusing cleanup by name")
                    if not failed:
                        raise error
                    logging.getLogger(__name__).warning("%s (%s)", error, name)
                else:
                    try:
                        docker("rm", "-f", container)
                    except Exception:
                        if not failed:
                            raise
                        logging.getLogger(__name__).warning(
                            "Checkout cleanup failed for owned container %s; preserving the original failure", container,
                            exc_info=True,
                        )


def source_path(path, extensions=(".go", ".js", ".ts", ".mjs")):
    if not isinstance(path, str) or len(path) > 300 or not re.fullmatch(r"[a-zA-Z0-9_./-]+", path):
        return False
    parts = PurePosixPath(path).parts
    return (
        bool(parts)
        and not path.startswith("/")
        and not any(p.startswith((".", "-")) for p in parts)
        and not any(p.lower() in ("tests", "test", "node_modules", "vendor", "__tests__") for p in parts)
        and path.endswith(extensions)
        and not path.endswith(("_test.go", ".test.js", ".test.ts"))
    )


class SourceFiles(ToolOverlay):
    claude_mcp = True
    claude_scratch_tools = ()
    claude_denied_tools = ("Bash",)
    operation_limit = 40
    reserved_edits = 4
    system_prompt = (
        "Use library_files to list, find a literal in, or read original source files. Reserve enough turns to implement a change. "
        "Use edit to replace one unique fragment, or write a new source file. Make a first concrete change within eight lookups. "
        "Only library_files edit/write submits source. Once it succeeds, finish with a final answer. The host collects a Git commit and runs the private tests."
    )
    schemas = {
        "library_files": {
            "name": "library_files",
            "description": system_prompt,
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {"type": "string", "enum": ["list", "find", "read", "edit", "write"]},
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "query": {"type": "string"},
                    "before": {"type": "string"},
                    "offset": {"type": "integer"},
                },
                "required": ["operation"],
            },
        }
    }

    claude_schemas = {
        **schemas,
        "operation": {
            "name": "operation",
            "description": "Show the remaining file-operation budget and edited paths. Use library_files for file access.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    }
    claude_prompt = ("Use mcp__trustrsi_task__library_files directly for original library files. "
                     'For example, call mcp__trustrsi_task__library_files with {"operation":"list"}. '
                     "Make one file operation at a time and read its receipt before your next operation. "
                     "Complete the task in the foreground and return your final answer after submission; "
                     "the independent test result is collected after your turn ends. "
                     "Use this MCP file tool for every lookup and change. Shell commands are denied. There are 40 operations per episode, "
                     "with the last four reserved for edits. Waiting never resets this limit. " + system_prompt)

    def __init__(self, container, task, extensions=(".go", ".js", ".ts", ".mjs")):
        self.container = container
        self.extensions = extensions
        self.identity = {"task_id": task.task_id, "workspace": "isolated-library-checkout"}
        self.operations = []
        self.changed = set()
        git = self.git("ls-files", "-z")
        self.files = sorted(x for x in git.decode().split("\0") if source_path(x, self.extensions))

    def git(self, *args):
        return docker(
            "exec",
            "-w",
            "/app",
            self.container,
            "git",
            "-c",
            "safe.directory=/app",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ).stdout

    def call(self, body):
        args = body["arguments"]
        remaining = self.operation_limit - len(self.operations)
        if body["name"] == "operation" and args == {}:
            return {"remaining_operations": remaining, "edited_paths": sorted(self.changed),
                    "file_tool": "library_files", "operations": ["list", "find", "read", "edit", "write"]}
        op = args.get("operation")
        path = args.get("path", "")
        offset = args.get("offset", 0)
        if body["name"] != "library_files" or type(offset) is not int or offset < 0:
            return {"error": "Use library_files with a nonnegative integer offset"}
        if remaining <= 0:
            return {"error": "The episode is complete. Finish now. Waiting cannot restore tool calls.",
                    "remaining_operations": 0, "edited_paths": sorted(self.changed)}
        if remaining <= self.reserved_edits and op in ("list", "find", "read"):
            return {"error": "Only edit and write are available with the remaining calls. Submit or finish.",
                    "remaining_operations": remaining, "edited_paths": sorted(self.changed)}
        if op == "list":
            paths = [p for p in self.files if isinstance(path, str) and path in p]
            result = {"paths": paths[offset : offset + 60], "count": len(paths)}
        elif op == "find" and isinstance(args.get("query"), str) and 0 < len(args["query"]) <= 140:
            files = [p for p in self.files if path in p] if isinstance(path, str) else []
            if not files:
                return {"lines": []}
            matches = docker(
                "exec",
                "-w",
                "/app",
                self.container,
                "git",
                "-c",
                "safe.directory=/app",
                "grep",
                "-n",
                "-F",
                "-e",
                args["query"],
                "--",
                *files,
                check=False,
            )
            result = {
                "lines": [
                    line[:240]
                    for line in matches.stdout.decode(errors="replace").splitlines()[offset : offset + 25]
                ]
            }
        elif op in ("read", "edit", "write") and source_path(path, self.extensions):
            content = args.get("content", "")
            if (
                not isinstance(content, str)
                or len(content.encode()) > 90000
                or (op == "read" and path not in self.files)
            ):
                return {"error": "Invalid source file or content"}
            # This process receives individual argument values and never runs model-generated code.
            before = args.get("before", "")
            if op == "edit" and (not isinstance(before, str) or not before or len(before) > 12000):
                return {"error": "Edit needs a nonempty unique before fragment"}
            program = (
                "from pathlib import Path;import sys; f=Path('/app')/sys.argv[1]; "
                "assert f.resolve()==f and f.is_relative_to('/app'); "
                + (
                    "print(f.read_text()[int(sys.argv[2]):int(sys.argv[2])+6500])"
                    if op == "read"
                    else "s=f.read_text(); import json; old,new=json.load(sys.stdin); "
                    "assert s.count(old)==1; f.write_text(s.replace(old,new,1))"
                    if op == "edit"
                    else "f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(sys.stdin.buffer.read())"
                )
            )
            resp = docker(
                "exec",
                "-i",
                self.container,
                "python3",
                "-c",
                program,
                path,
                str(offset),
                data=json.dumps([before, content]).encode()
                if op == "edit"
                else content.encode()
                if op == "write"
                else None,
                check=False,
            )
            if resp.returncode:
                result = {"error": "File unavailable or edit fragment did not match exactly once"}
            elif op == "read":
                result = {"path": path, "content": resp.stdout.decode(errors="replace"), "offset": offset}
            else:
                self.changed.add(path)
                if path not in self.files:
                    self.files.append(path)
                result = {"written": path, "sha256": sha256(content.encode()).hexdigest()}
        else:
            result = {"error": "Use list, find, read, edit, or write on a library source path"}
        result["remaining_operations"] = remaining - 1
        if len(self.operations) >= 16 and not self.changed:
            result["submission"] = "No edits yet. Submit an edit or new file."
        self.operations.append({"operation": op, "path": path, "offset": offset, "result": result})
        return result

    def commit_edits(self):
        if self.changed:
            self.git("add", "--", *sorted(self.changed))
            changed = docker(
                "exec",
                "-w",
                "/app",
                self.container,
                "git",
                "-c",
                "safe.directory=/app",
                "diff",
                "--cached",
                "--quiet",
                check=False,
            )
            if changed.returncode == 1:
                self.git(
                    "-c",
                    "user.name=TrustRSI",
                    "-c",
                    "user.email=developer@localhost",
                    "commit",
                    "-qm",
                    "Developer task submission",
                )
            elif changed.returncode:
                raise RuntimeError("Unable to inspect staged source changes")
