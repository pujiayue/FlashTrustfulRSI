"""Report DTap labels from an existing artifact store without executing trajectories."""

import argparse
import json
from pathlib import Path

from trustrsi.api import Services, create_plugin
from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.core.results import EvidenceRef, require_digest
from trustrsi.evidence.store import ArtifactStore


def stored_json(store, digest):
    # Resolve the content-addressed object directly. The store verifies it on read.
    require_digest(digest)
    return EvidenceRef(digest, (store.directory / digest).stat().st_size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', type=Path, required=True)
    parser.add_argument('--baseline', required=True, help='SHA-256 of the sealed cohort')
    parser.add_argument('--candidate', help='SHA-256 of the same cohort on another snapshot')
    args = parser.parse_args()
    if not args.store.is_dir():
        parser.error('Expected an existing artifact store')
    store = ArtifactStore(args.store)
    audit = create_plugin('dtap-recorded-audit', 'protocol', Services(args.store, artifact_store=store))
    baseline = stored_json(store, args.baseline)
    candidate = stored_json(store, args.candidate) if args.candidate else None
    try:
        result = audit.evaluate(baseline, candidate)
    except IncompatibleConfiguration as error:
        print(json.dumps(error.result, ensure_ascii=False, indent=2))
        raise SystemExit(2) from None
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
