"""User-facing flags for the existing compose lifecycle; no second executor."""

import argparse

from .commands import main as compose


def main(argv=None):
    parser = argparse.ArgumentParser(prog='trustrsi run', description=__doc__)
    parser.add_argument('--config', required=True, help='YAML or JSON experiment configuration')
    parser.add_argument('--algorithm', '--algo')
    parser.add_argument('--agent-harness', '--harness', dest='harness')
    parser.add_argument('--model', choices=('deepseek-flash',))
    parser.add_argument('--metrics', help='Comma-separated passive metric plugin names')
    parser.add_argument('--output-dir', default='.', help='Parent directory; writes runs/JOB_ID')
    parser.add_argument('--job-id', help='Unique dev-dsflash-compose-NAME; never reuse a finished job')
    parser.add_argument('--image', help='Immutable local Docker image sha256 digest')
    parser.add_argument('--check-only', action='store_true', help='Validate without calling a model')
    parser.add_argument('--set', dest='overrides', action='append', default=[], metavar='PATH=VALUE')
    args = parser.parse_args(argv)
    options = ['plan' if args.check_only else 'run', '--config', args.config, '--root', args.output_dir]
    for flag, value in (('--job-id', args.job_id), ('--image', args.image)):
        if value is not None:
            options.extend((flag, value))
    overrides = list(args.overrides)
    for key, value in (('algorithm.name', args.algorithm), ('harness', args.harness), ('model', args.model)):
        if value is not None:
            overrides.append(f'{key}={value}')
    if args.metrics is not None:
        import json
        names = [name.strip() for name in args.metrics.split(',')]
        if not all(names) or len(names) != len(set(names)):
            parser.error('--metrics requires distinct nonempty plugin names')
        overrides.append('evaluators=' + json.dumps(names))
    for assignment in overrides:
        options.extend(('--set', assignment))
    return compose(options)
