"""Plugin-first CLI; historical experiments remain explicit compatibility commands."""
import argparse,json,sys

def main():
    if sys.argv[1:2] == ['plugin']:
        from .developer.scaffold import main as plugin_main
        raise SystemExit(plugin_main(sys.argv[2:]))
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
    from flashtrustfulrsi.cli_v04 import main as compatible_main
    return compatible_main()
