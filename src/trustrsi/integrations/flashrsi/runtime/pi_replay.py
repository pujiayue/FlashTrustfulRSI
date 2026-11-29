"""Resolve disposable Pi checkout and working-directory paths for exact replay."""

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
