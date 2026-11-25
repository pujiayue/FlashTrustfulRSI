"""Identify the FlashRSI checkout actually imported by this Python process."""

from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from re import fullmatch
import subprocess

from .compatibility import FlashRSICompatibilityError


SUPPORTED_COMMITS = frozenset({
    '8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f',
    '560f02dfaa415be808647ae4c70d149423879cba',
})


@dataclass(frozen=True)
class NativeVersion:
    package_file: Path
    checkout: Path
    commit: str | None

    @property
    def supported(self):
        return self.commit in SUPPORTED_COMMITS if self.commit is not None else None

    def require_supported(self):
        if self.supported is not True:
            raise FlashRSICompatibilityError(
                f'Unverified FlashRSI checkout at {self.checkout}: {self.commit or "Git identity unavailable"}'
            )


def checkout_commit(checkout):
    # A source export may live inside a different Git repo. Its enclosing
    # repo cannot identify the imported upstream code.
    if not (checkout / '.git').exists():
        return None
    try:
        command = ['git', '-C', str(checkout), 'rev-parse']
        git_root, commit = subprocess.check_output(
            [*command, '--show-toplevel', 'HEAD'], stderr=subprocess.DEVNULL, text=True, timeout=10,
        ).splitlines()
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if Path(git_root).resolve() == checkout and fullmatch('[a-f0-9]{40}', commit):
        return commit
    return None


def imported_version():
    try:
        native = import_module('flashrsi')
    except ImportError as error:
        raise FlashRSICompatibilityError('Cannot import FlashRSI') from error
    package_file = Path(native.__file__).resolve()
    checkout = package_file.parent.parent
    return NativeVersion(package_file, checkout, checkout_commit(checkout))
