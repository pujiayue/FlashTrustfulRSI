"""Recognize one bounded Python compatibility failure from a changed candidate module."""
import ast
from hashlib import sha256
import re


def removed_module_function(stderr,before,after):
    """Require an actual missing-attribute traceback and a removed original function.

    This is deliberately narrower than treating every Python/container exception
    as an agent failure. Missing dependencies, API errors and unchanged code do
    not qualify. The original failure status and stderr remain evidence.
    """
    matches=re.findall(r"(?m)^AttributeError: module '(runtime(?:\.[A-Za-z_]\w*)+)' "
                       r"has no attribute '([A-Za-z_]\w*)'$",stderr)
    if len(matches)!=1 or 'Traceback (most recent call last):' not in stderr:
        return None
    module,symbol=matches[0]
    path=module.replace('.','/')+'.py'
    if path not in before or path not in after or before[path]==after[path]:
        return None
    try:
        original=ast.parse(before[path])
        current=ast.parse(after[path])
    except (SyntaxError,ValueError):
        return None
    if not any(isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name==symbol
               for node in original.body):
        return None
    # A remaining declaration/assignment/import needs another explanation;
    # never turn an ambiguous attribute error into an authenticated task zero.
    if any((isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and node.name==symbol)
           or (isinstance(node,ast.Name) and isinstance(node.ctx,ast.Store) and node.id==symbol)
           or (isinstance(node,ast.alias) and (node.asname or node.name.split('.')[0])==symbol)
           for node in ast.walk(current)):
        return None
    return dict(type='CandidateCodeFailure',kind='removed_module_function',file=path,symbol=symbol,
                previous_sha256=sha256(before[path]).hexdigest(),candidate_sha256=sha256(after[path]).hexdigest(),
                stderr_sha256=sha256(stderr.encode()).hexdigest(),
                validator='missing native module attribute plus removed original Python function')
