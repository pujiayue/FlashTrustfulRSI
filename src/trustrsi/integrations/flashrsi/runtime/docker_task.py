"""Run a bounded Docker CLI command for an isolated benchmark task."""

import subprocess


def docker(*args, data=None, check=True, timeout=90):
    return subprocess.run(
        ["docker", *map(str, args)], input=data, capture_output=True, check=check, timeout=timeout
    )
