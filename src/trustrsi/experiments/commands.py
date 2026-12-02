"""Command parsing and dispatch for the bounded compose entry point."""

import argparse
import asyncio
import json
from pathlib import Path
import re
import tempfile

from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.registry import audit_plugins
from trustrsi.integrations.flashrsi import native_inventory
from trustrsi.provider import write_json

from .runners.compose import execute
from .outcomes import ExecutionFailure


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('inventory', 'plan', 'run', 'evaluate','inspect-recovery','recover-audit','audit-dgm-swe'))
    parser.add_argument('--source-run',type=Path)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--root', default='.')
    parser.add_argument('--job-id')
    parser.add_argument('--image')
    parser.add_argument('--set', dest='overrides', action='append', default=[],
                        metavar='PATH=VALUE', help='Override an existing YAML configuration field')
    parser.add_argument('--evaluators',help='Passive audit plugins for recovered observations; does not change native selection')
    args = parser.parse_args(argv)
    if args.action == 'audit-dgm-swe':
        if not args.source_run:parser.error('--source-run required')
        from trustrsi.dgm_swe_audit import audit_completed
        print(json.dumps(audit_completed(args.source_run),indent=2,ensure_ascii=False));return
    if args.action == 'inventory':
        print(json.dumps({'scope': 'upstream_available_not_all_runtime_verified', **native_inventory()}, indent=2))
        return
    if args.evaluators and args.action not in ('inspect-recovery','recover-audit'):
        parser.error('--evaluators is a recovery override; for a new run set evaluators in its hashed configuration')
    if args.action in ('inspect-recovery','recover-audit'):
        if args.overrides:
            parser.error('Recovery uses the sealed configuration; overrides are not allowed')
        if not args.source_run:parser.error('--source-run required')
        from trustrsi.composition_recovery import prepare
        spec=prepare(args.source_run)
        if args.evaluators:
            spec['evaluators']=args.evaluators.split(',')
            audit_plugins(spec['evaluators'],Path('.'))
        if args.action=='inspect-recovery':
            print(json.dumps({'recovery':spec['recovery'],'cached_audits':spec['cached_audits']},indent=2));return
        if args.config:parser.error('Recovery derives its configuration from the sealed source; do not override --config')
        args.image=args.image or spec['image']
        if args.image!=spec['image']:parser.error('Recovery must retain the source target runtime image')
        with tempfile.TemporaryDirectory(prefix='ftrsi-audit-recovery-') as temp:
            config=Path(temp)/'config.json';write_json(config,spec)
            return main(['evaluate','--config',str(config),'--root',args.root,'--job-id',args.job_id or '', '--image',args.image])
        return
    if not args.config:
        parser.error('--config required')
    requires_job_id = args.action in ('run','evaluate') or (args.action=='plan' and args.job_id is not None)
    if requires_job_id and not re.fullmatch(r'dev-dsflash-compose-[a-z0-9-]{1,32}',args.job_id or ''):
        parser.error('A development-only job ID is required')
    try:
        return asyncio.run(execute(args))
    except ExecutionFailure as error:
        print(json.dumps({'status':'failed','component':'experiment-execution',
            'error_type':error.error_type,'reasons':[str(error)],'run_directory':error.directory},
            ensure_ascii=False,indent=2))
        raise SystemExit(1) from None
    except IncompatibleConfiguration as error:
        print(json.dumps(error.result, ensure_ascii=False, indent=2))
        raise SystemExit(2) from None
    except (ValueError, TypeError, KeyError) as error:
        print(json.dumps({'status': 'invalid', 'component': 'experiment-config',
                          'reasons': [str(error)]}, ensure_ascii=False, indent=2))
        raise SystemExit(2) from None
