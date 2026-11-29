"""Resolve disposable Pi checkout and working-directory paths for exact replay."""

from copy import deepcopy
import re

PI_CHECKOUT = re.compile(
    r'(?m)^(- Main documentation: |- Additional docs: |- Examples: |<project_instructions path=")'
    r'(/tmp/checkout-[a-z0-9_]{8})(?=/runtime/pi_native/reference/|/AGENTS\.md">)'
)
PI_CWD = re.compile(r'(<cwd>\n)(/tmp/flashrsi-pi-[a-z0-9_]{8}/work)(?=\n</cwd>)')


def pi_sandbox_paths(request):
    system = next((m["content"] for m in request["messages"] if m.get("role") == "system"), "")
    paths = {}
    for identity, regex in (("<pi checkout>", PI_CHECKOUT), ("<pi workdir>", PI_CWD)):
        matches = {m[2] for m in regex.finditer(system)}
        if len(matches) > 1:
            raise ValueError("Ambiguous Pi sandbox paths in the sealed request")
        if matches:
            paths[identity] = matches.pop()
    return paths


def replace_paths(value, paths):
    for source, target in paths.items():
        value = value.replace(source, target)
    return value


def relocate_arguments(message, paths):
    if not message.get("tool_calls"):
        return message
    return {**message, "tool_calls": [
        {**call, "function": {
            **call["function"],
            "arguments": replace_paths(call["function"]["arguments"], paths),
        }}
        for call in message["tool_calls"]
    ]}


def normalize_pi_request(request):
    paths = {path: identity for identity, path in pi_sandbox_paths(request).items()}
    messages = []
    for original in request["messages"]:
        entry = relocate_arguments(original, paths)
        if entry.get("role") in ("system", "tool") and isinstance(entry.get("content"), str):
            entry = {**entry, "content": replace_paths(entry["content"], paths)}
        messages.append(entry)
    return {**request, "messages": messages}


def replay_pi_reply(reply, previous, current):
    archived, fresh = pi_sandbox_paths(previous), pi_sandbox_paths(current)
    if archived.keys() != fresh.keys():
        raise ValueError("Pi replay changed its sandbox layout")
    aliases = {path: fresh[name] for name, path in archived.items()}
    result = deepcopy(reply)
    for choice in result["choices"]:
        choice["message"] = relocate_arguments(choice["message"], aliases)
    return result
