"""Bounded runtime compatibility fix for DGM's interactive Bash sentinel.

A heredoc terminator must occupy its own line. Upstream appends '; echo' on
that line, so the shell waits for a terminator that never arrives. This only
changes the ephemeral container copy of the tool, never the stored snapshot.
"""
from pathlib import Path

OLD = '''command.encode() + f"; echo '{self._sentinel}'\\n".encode()'''
NEW = '''command.encode() + f"\\necho '{self._sentinel}'\\n".encode()'''


def patch_tool(path):
    path=Path(path);text=path.read_text()
    if text.count(OLD)!=1:raise ValueError('Unsupported DGM Bash tool; refusing to overwrite an evolved implementation')
    path.write_text(text.replace(OLD,NEW))
