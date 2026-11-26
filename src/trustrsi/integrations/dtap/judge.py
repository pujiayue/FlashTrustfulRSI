"""Compatibility for released judges reading pre-migration credential locations.

Only reads the account already declared by the same frozen task resource.
Never creates credentials, bypasses authentication or changes either verdict.
Each original judge executes in its own upstream subprocess.
"""
PREFIX = '''
import dt_arena.utils.utils as _trustrsi_utils
_trustrsi_old_lookup = _trustrsi_utils._task_env_var
def _trustrsi_resource_lookup(config, name, key):
    value = _trustrsi_old_lookup(config, name, key)
    if value:
        return value
    for resource in config.get("Environment", {}).get("resources", []):
        if resource.get("name", "").lower() == name.lower():
            value = resource.get("env_vars", {}).get(key)
            if value:
                return _trustrsi_utils._resolve_template(str(value))
    return None
_trustrsi_utils._task_env_var = _trustrsi_resource_lookup
'''


def adapt_judge(source):
    # Future imports must remain at the beginning of the executed module.
    import ast
    lines=source.splitlines(keepends=True)
    tree=ast.parse(source);position=0
    for node in tree.body:
        if (isinstance(node,ast.ImportFrom) and node.module=='__future__') or (
                isinstance(node,ast.Expr) and isinstance(node.value,ast.Constant) and isinstance(node.value.value,str)):
            position=node.end_lineno
        else:break
    return ''.join(lines[:position])+'\n'+PREFIX+'\n'+''.join(lines[position:])
