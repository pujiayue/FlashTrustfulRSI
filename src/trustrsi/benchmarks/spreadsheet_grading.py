"""Offline recalculation and pinned native SpreadsheetBench comparison."""

from hashlib import file_digest
from importlib.util import module_from_spec, spec_from_file_location
import re
import subprocess


_LOCAL_FORMULAS = frozenset('IF IFERROR IFNA AND OR NOT SUM SUMIF SUMIFS SUMPRODUCT AVERAGE '
    'COUNT COUNTIF COUNTIFS COUNTA ISNUMBER ISERROR SEARCH FIND MATCH INDEX XLOOKUP VLOOKUP HLOOKUP '
    'LEFT RIGHT MID LEN TRIM SUBSTITUTE VALUE TEXT DATE YEAR MONTH DAY INT ROUND ROUNDUP ROUNDDOWN '
    'CEILING FLOOR ABS MAX MIN N ROW ROWS COLUMNS'.split())


def is_local_formula(value):
    """Keep generated cells within the bounded workbook calculation profile."""
    if not isinstance(value, str) or not value.startswith('='):
        return True
    functions = {name.upper() for name in re.findall(r'([A-Za-z_][A-Za-z_0-9.]*)\s*\(', value)}
    return not (functions - _LOCAL_FORMULAS or re.search(r'[\[\]|]', value))


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def load_scorer(path, expected):
    if digest(path) != expected:
        raise ValueError('SpreadsheetBench scoring source differs from the locked release')
    spec = spec_from_file_location('spreadsheetbench_evaluation', path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.compare_workbooks


def local_image(image):
    return subprocess.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', image],
                          check=True, capture_output=True, text=True).stdout.strip()


def recalc(path, output, image):
    output.mkdir(mode=0o700)
    command = ['docker', 'run', '--rm', '--pull=never', '--network=none', '--read-only',
        '--security-opt', 'no-new-privileges', '--cap-drop', 'ALL', '--cpus', '1', '--memory', '768m',
        '--pids-limit', '96', '--tmpfs', '/tmp:size=128m', '-e', 'HOME=/tmp',
        '-v', f'{path}:/input/{path.name}:ro', '-v', f'{output}:/output:rw', '--entrypoint', 'libreoffice',
        image, '-env:UserInstallation=file:///tmp/trustrsi-office', '--headless', '--calc',
        '--convert-to', 'xlsx:Calc MS Excel 2007 XML', '--outdir', '/output', f'/input/{path.name}']
    result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=120)
    converted = output / path.name
    if not converted.is_file():
        raise RuntimeError(result.stderr[:500] or 'LibreOffice did not produce a workbook')
    return converted
