"""Distinguish a native final answer from a usable native tool environment."""
import subprocess
import re
from functools import lru_cache


_CODEX_DEPENDENCY_PROBE_SECONDS = 90


class CandidateExecutionFailure(ValueError):
    """An authenticated pre-inference child-code error, with its native trajectory."""
    def __init__(self, trajectory):
        super().__init__(trajectory.error_message)
        self.trajectory = trajectory


def isolated_candidate_error(document, *, role, snapshot, initial_snapshot, calls, wire_errors):
    """Keep pre-inference child-code errors available to native screening.

    This does not relax final audit execution or provider/environment failures.
    The native grader still receives an error trajectory, never a success.
    """
    return (role == 'source' and snapshot != initial_snapshot
            and document.get('status') == 'error' and not document.get('output')
            and bool(document.get('error_message')) and calls == 0 and not wire_errors
            and not infrastructure_issues(document))


def infrastructure_issues(document):
    issues=[]
    for event in document.get('messages',()):
        if event.get('type')!='error':continue
        message=event.get('message','')
        if any("No module named '"+name+"'" in message for name in ('tree_sitter','tree_sitter_bash')):
            issues.append({'code':'native_shell_dependency_missing','message':message})
    return issues


def preflight_native_image(image,harness):
    """Only inspect an existing immutable image; no model calls or image pulls."""
    # Docker accepts abbreviated image IDs.  TrustRSI must not: the exact image
    # digest is part of the sealed recipe identity for every native harness.
    if not re.fullmatch(r'sha256:[0-9a-f]{64}',image):raise ValueError('Immutable runtime image required')
    if harness!='codex':return
    _check_codex_image(image)


@lru_cache(maxsize=64)
def _check_codex_image(image):
    """An immutable image needs one successful dependency check per process.

    Exceptions are never cached. No result is shared with another process or
    image, and the native runtime still has to start every real task container.
    """
    command=['docker','run','--rm','--pull=never','--network=none','--read-only',
        '--cap-drop=ALL','--security-opt=no-new-privileges','--user','65534:65534',
        '--cpus','1','--memory','256m','--pids-limit','64',image,'python','-B','-c',
        'from tree_sitter import Language,Parser,Query,QueryCursor; import tree_sitter_bash; '
        'parser=Parser(Language(tree_sitter_bash.language())); '
        'assert not parser.parse(b"python --version").root_node.has_error']
    try:
        subprocess.run(command, check=True, capture_output=True, text=True, timeout=_CODEX_DEPENDENCY_PROBE_SECONDS)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'Codex runtime dependency preflight timed out after {_CODEX_DEPENDENCY_PROBE_SECONDS} seconds') from None
    except subprocess.CalledProcessError as exc:
        raise RuntimeError('Codex runtime dependency preflight failed: '+(exc.stderr or '')[-1500:]) from None
