import json
from pathlib import Path
import unittest

from .boundary_scan import private_accesses


class VNextPrivateBoundary(unittest.TestCase):
    def test_private_access_only_in_adapter_or_frozen_historical_allowlist(self):
        root = Path(__file__).resolve().parents[3]
        allowed = json.loads((root / 'docs/architecture/baseline/native-private-allowlist.json').read_text())
        for path, interfaces in private_accesses(root).items():
            for name, count in interfaces.items():
                self.assertLessEqual(count, allowed.get(path, {}).get(name, 0), f'{path}: {name}')
