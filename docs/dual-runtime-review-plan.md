# Dual interpreter runtime: local review candidate only

No image has been built, uploaded or installed. No API calls or new jobs were started. Job03 and official scoring images are unchanged. The normal CLI has no flag enabling this candidate yet; `run_agent(..., runtime_config=...)` is an explicit integration hook for a separately frozen future configuration, not permission to launch it.

## Existing runtime evidence

Native controller image `sha256:27fa9bd30a15caf96cbc34e6ceb7aecbd578ac2e16fae9ff98eab623e4467836` has Python 3.12.3, pytest 9.0.2, glibc 2.39, and no simplejson/pytz. Three existing SWE images each have a **testbed** Python 3.9.21 with pytest 8.3.5, simplejson 3.20.1, pytz 2025.2. Their default conda-base Python 3.11.5 does not provide these dependencies.

Donors:
- 1702: `sha256:7a7e50678e22a9467ba553b1ea7118d4ca27d8903bc76023bee55265ffbcb2f2`
- 1810: `sha256:4ccedd6e9e62e7d9453092875085e1d159e4144f6448b486e23d2c315e9eea8a`
- 2123: `sha256:ccfdfe3a11d22c24a63b8c3785abd213a4fac3fe7a8f3015fd3589c4792a65fd`

Task source setup.py requires pytest, pytz, simplejson; 2123 additionally requires packaging>=17.0 (donor has 25.0). Never substitute shims or copy a CPython 3.9 C extension into Python 3.12.

## Candidate design

`python -m flashtrustfulrsi.dual_runtime --controller-image SHA256 --donor-image SHA256` only prints a JSON plan and Dockerfile, never builds. A concrete immutable 1810 donor plan is checked in under configs/runtime-plans. Each task should use its corresponding donor, with a separately recorded runtime digest.

The Dockerfile copies the **complete** donor `/opt/miniconda3/envs/testbed` environment at its original prefix into the controller image. No network, pip, apt, install or loose-extension copy. Donor glibc is 2.35, controller glibc is 2.39; observed ABI prerequisites are plausible, not yet runtime-verified.

Opt-in launcher always executes `/usr/local/bin/python -B /workspace/entry.py` for the controller. Only after answer-free task checkout is copied to `/tmp/task`, the preflight checks controller Python 3.12, then invokes the absolute task Python 3.9. Task tool PATH begins with the testbed bin; PYTHONPATH is fixed to `/tmp/task/src`; inherited PYTHONHOME is removed and user-site is disabled. It verifies `marshmallow.__file__` resolves within the current task source, not `/testbed` or the installed donor package, and verifies real dependency versions. It refuses a missing/symlinked task src rather than falling back. Meta-agent editing a non-marshmallow tree must continue to use the old controller runtime, not this task-specific hook.

This preserves original agent/search/scoring logic. It does not prevent candidate code from explicitly choosing another interpreter, overwriting its tools, or changing environment variables later. Preflight evidence must not be presented as enforcement of all later shell commands.

## Required subsequent review and acceptance (not executed)

1. Approve offline build in a new isolated build context, using `--network=none --pull=false`. Verify both base images already exist. Never reuse an existing running image tag.
2. Record exact derived image ID, Dockerfile/config/source hashes and donor ID in a **new** job manifest. Do not resume job03 or reuse prior cached episodes.
3. Verify DockerSandbox resource/no-network probe. In a disposable answer-free task checkout run preflight and zero-inference imports plus pytest collection. Confirm source origin points to the candidate checkout and that no `/testbed` fallback occurs. Test missing source/dependency/wrong-controller cases fail before model calls.
4. For future repeated preflight, keep evidence per invocation. The controller launcher has an explicit runtime_config hook but no CLI rollout, manifest integration or paid job enabling in this candidate.
5. Only after these checks decide whether a new authorized run is warranted. Existing SWE scoring interpreter and frozen test definitions remain unchanged.

## Optional pytest output compatibility

`--pytest-report-all` records `PYTEST_ADDOPTS=-rA`; default is empty and unchanged runs do not use this path. It only adds pytest summary output, not test definitions or search/scoring behavior. It may help the original parser see per-test rows, but tail truncation, cross-attempt stale reports, and failure to bind reports to the final patch remain separate problems. This option does not resolve final-patch evidence validity.
