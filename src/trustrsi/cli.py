"""Plugin-first CLI; historical experiments remain explicit compatibility commands."""
import argparse,json,sys

def main():
    if sys.argv[1:2] == ['plugin']:
        from .developer.scaffold import main as plugin_main
        raise SystemExit(plugin_main(sys.argv[2:]))
    if sys.argv[1:2] == ['compatibility']:
        from pathlib import Path
        from .core.applicability import MODES, check_compatibility
        parser = argparse.ArgumentParser(prog='trustrsi compatibility')
        parser.add_argument('component')
        parser.add_argument('--algorithm')
        parser.add_argument('--benchmark')
        parser.add_argument('--harness')
        parser.add_argument('--primary-metric')
        parser.add_argument('--mode', choices=sorted(set(MODES.values())))
        parser.add_argument('--max-steps', type=int)
        parser.add_argument('--capabilities', type=Path)
        args = parser.parse_args(sys.argv[2:])
        result = check_compatibility(args.component, mode=args.mode, algorithm=args.algorithm,
                                     benchmark=args.benchmark, harness=args.harness,
                                     primary_metric=args.primary_metric, max_steps=args.max_steps,
                                     capabilities=json.loads(args.capabilities.read_text()) if args.capabilities else None)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result['status'] == 'invalid':
            raise SystemExit(2)
        return
    if sys.argv[1:2] == ['compose']:
        from .experiments.commands import main as compose_main
        return compose_main(sys.argv[2:])
    if sys.argv[1:2] in (['catalog'],['check']):
        from .core.registry import describe,preflight
        from .core.taxonomy import TAXONOMY_VERSION
        parser=argparse.ArgumentParser(description=__doc__)
        parser.add_argument('command',choices=['catalog','check'])
        parser.add_argument('--plugins');parser.add_argument('--capabilities')
        args=parser.parse_args()
        if args.command=='catalog': result={'schema':'ftrsi.plugins.v1','plugins':describe()}
        else:
            if not args.plugins or not args.capabilities: parser.error('check requires --plugins and --capabilities JSON file')
            from pathlib import Path
            result=preflight(args.plugins.split(','),json.loads(Path(args.capabilities).read_text()))
        result['taxonomy_version'] = TAXONOMY_VERSION
        print(json.dumps(result,ensure_ascii=False,indent=2));return
    from trustrsi.cli_v04 import main as compatible_main
    return compatible_main()
