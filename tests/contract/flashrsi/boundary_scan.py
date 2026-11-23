"""Identify direct dependencies on the tracked native private interfaces."""

import ast
from collections import Counter


_NATIVE_MEMBERS = {
    '_AGENTS', '_ALGORITHMS', '_BENCHMARKS', '_env_runner', '_evolve', '_last_boxed',
    '_record', '_run_dir', '_sequence', '_trajectory_record',
}


def _private_native(path):
    parts = path.split('.')
    return parts[0] == 'flashrsi' and any(part.startswith('_') for part in parts[1:])


def private_accesses(root):
    result = {}
    for directory in ('src/flashtrustfulrsi', 'scripts', 'tools', 'examples'):
        for source in sorted((root / directory).rglob('*.py')):
            path = source.relative_to(root).as_posix()
            if path.startswith('src/flashtrustfulrsi/integrations/flashrsi/'):
                continue
            found = Counter()
            for node in ast.walk(ast.parse(source.read_bytes())):
                if isinstance(node, ast.Attribute) and node.attr in _NATIVE_MEMBERS:
                    found[node.attr] += 1
                if isinstance(node, ast.Import):
                    found.update(alias.name for alias in node.names if _private_native(alias.name))
                if isinstance(node, ast.ImportFrom) and (node.module or '').split('.')[0] == 'flashrsi':
                    names = (f'{node.module}.{alias.name}' for alias in node.names)
                    found.update(name for name in names if _private_native(name))
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if node.value in _NATIVE_MEMBERS or _private_native(node.value):
                        found[node.value] += 1
            if found:
                result[path] = dict(sorted(found.items()))
    return result
