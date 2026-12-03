"""Replay public lookup results from prior Codex requests without refetching them."""

from collections import deque
from dataclasses import dataclass
import json
import re
import shlex
from time import sleep

from .runtime.public_search import PublicSearchTools
from .web_research import archived_public_tools


_BRIDGE = "python /workspace/environment/tool.py"
TEMP_FILE_INSPECTION = "find /tmp -maxdepth 3 -type f 2>/dev/null | head -100"
_INSPECTION = {
    f"{_BRIDGE} --list",
    *(f"{_BRIDGE} --describe {name}" for name in PublicSearchTools.schemas),
    "find /workspace -maxdepth 3 -type f | head -50",
    TEMP_FILE_INSPECTION,
    "cat /workspace/environment/catalog.json",
    "sed -n '1,240p' /workspace/environment/tool.py",
}


@dataclass(frozen=True)
class PublicObservation:
    request: dict
    result: dict
    delay: float = 0


def _tool_name(command, output):
    try:
        tokens = shlex.split(command)
    except ValueError:
        if ("\n" not in command and any(command.startswith(f"{_BRIDGE} {name} ") for name in PublicSearchTools.schemas)
                and "Process exited with code 2" in output and re.search("unexpected EOF|syntax error", output)):
            return None
        raise
    if len(tokens) != 4 or tokens[:2] != _BRIDGE.split() or tokens[2] not in PublicSearchTools.schemas:
        raise ValueError("Unexpected command in the archived public lookup")
    if shlex.join(tokens) != command:
        if (command.endswith("'}") and tokens[3].endswith("}")
                and shlex.join([*tokens[:3], tokens[3][:-1]]) == command[:-1]
                and "Process exited with code 1" in output and "JSONDecodeError: Extra data" in output
                and isinstance(json.loads(tokens[3][:-1]), dict)):
            # An extra literal brace reached the bridge, but JSON parsing stopped the lookup.
            return None
        raise ValueError("Unexpected command in the archived public lookup")
    return tokens[2], json.loads(tokens[3])


def observations(archive):
    """Match every recorded public lookup to its terminal shell output."""
    history = archive.entries[-1][0]["input"]
    calls = [row for row in history if row.get("type") in ("function_call", "custom_tool_call")]
    outputs = {row["call_id"]: row["output"] for row in history if row.get("type") == "function_call_output"}
    if len(calls) != len(outputs):
        raise ValueError("Missing archived public shell replies")
    observations = []
    pending = {}
    seen_urls = set()
    for call in calls:
        args = json.loads(call["arguments"])
        output = outputs[call["call_id"]]
        if call["type"] != "function_call":
            raise ValueError("Unexpected custom tool in the public lookup archive")
        delay = 0
        if call["name"] == "write_stdin" and args.get("chars") == "":
            name, arguments, delay = pending.pop(str(args["session_id"]))
        elif (call["name"] == "exec_command" and args.get("workdir") == archive.original_task_root
              and args.get("sandbox_permissions") == "use_default" and args.get("login") is False
              and args.get("tty") is False):
            if args["cmd"] in _INSPECTION:
                continue
            decoded = _tool_name(args["cmd"], output)
            if decoded is None:
                continue
            name, arguments = decoded
            if session := re.search(r"Process running with session ID (\d+)", output):
                limit = args["yield_time_ms"]
                if session[1] in pending or not 0 < limit <= 15000 or output.split("Output:\n", 1)[-1].strip():
                    raise ValueError("Invalid archived public lookup process")
                pending[session[1]] = name, arguments, (limit + 500) / 1000
                continue
        else:
            raise ValueError("Unsupported public lookup process interaction")
        if pending or "Process exited with code 0" not in output:
            raise ValueError("Public lookup did not preserve ordered, complete output")
        _, data = re.split(r"(?:Final output|Output):\n", output, maxsplit=1)
        result = json.loads(data)
        if not isinstance(result, dict) or not isinstance(arguments, dict):
            raise ValueError("Invalid public lookup arguments or result")
        if len(observations) >= 16:
            if result != {"error": "Public lookup limit reached"}:
                raise ValueError("Archived public lookup exceeded its limit")
            continue
        if name == "public_search" and set(arguments) == {"query"} and isinstance(arguments["query"], str):
            seen_urls.update(hit["url"] for hit in result.get("matches", ()))
        elif not (name == "read_result" and set(arguments) == {"url"} and isinstance(arguments["url"], str)
                  and (arguments["url"] in seen_urls or result == {"error": "ValueError"})):
            raise ValueError("Archived read is outside its observed public results")
        observations.append(PublicObservation({"name": name, "arguments": arguments}, result, delay))
    if pending or not seen_urls:
        raise ValueError("Missing complete archived public retrieval evidence")
    return tuple(observations)


def bind_archived_search(runtime, inputs, observed, boundary_reached):
    """Provide exact previous results while the native runtime replays its old turns."""
    queue = deque(observed)

    async def execute(agent, task):
        tools = PublicSearchTools(task)
        if (tools.identity != inputs["environment"] or agent.snapshot.id != inputs["snapshot_id"]
                or task.question != inputs["original_prompt"]):
            raise ValueError("Public retrieval task or snapshot changed")
        original = tools.call

        def replay(body):
            if not queue:
                if len(tools.records) < 16 and not boundary_reached():
                    raise ValueError("Unrecorded public request before the verified native boundary")
                return original(body)
            entry = queue.popleft()
            if entry.request != body:
                raise ValueError("Public retrieval input differs from the archived operation")
            if entry.delay:
                sleep(entry.delay)
            tools.records.append({"tool": body["name"], "arguments": body["arguments"], "result": entry.result})
            tools.urls.update(hit["url"] for hit in entry.result.get("matches", ()))
            return entry.result

        tools.call = replay
        token = archived_public_tools.set(lambda _: tools)
        try:
            result = await runtime(agent, task)
            if queue:
                raise ValueError("Native audit did not consume all recorded public lookups")
            return result
        finally:
            archived_public_tools.reset(token)

    return execute
