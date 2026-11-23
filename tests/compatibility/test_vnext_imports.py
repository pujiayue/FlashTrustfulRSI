from importlib import import_module
import inspect
import json
from pathlib import Path
import unittest

from flashtrustfulrsi import api


class HistoricalImports(unittest.TestCase):
    def test_public_surface_and_signatures_match_frozen_baseline(self):
        root = Path(__file__).resolve().parents[2]
        before = json.loads((root / 'docs/architecture/baseline/manifest.json').read_text())['public_compatibility']
        from flashtrustfulrsi.integrations.flashrsi import native_inventory

        self.assertEqual(api.__all__, before['exports'])
        self.assertEqual(str(inspect.signature(api.TrustSession.audit)), before['audit'])
        self.assertEqual(str(inspect.signature(api.TrustSession.evolve)), before['evolve'])
        self.assertEqual(str(inspect.signature(api.create_benchmark)), before['create_benchmark'])
        self.assertEqual(str(inspect.signature(native_inventory)), before['inventory'])

    def test_legacy_symbols_are_identical_to_new_implementations(self):
        composition = import_module('flashtrustfulrsi.composition')
        self.assertIs(composition, import_module('flashtrustfulrsi.protocols.session'))
        self.assertIs(composition.TrustSession, api.TrustSession)
        exports = {
            'experiments.commands': ('main',),
            'experiments.configs.compose': ('load_spec', 'SCHEMA'),
            'experiments.runners.compose': ('native_preflight', 'execute'),
        }
        for module, names in exports.items():
            for name in names:
                self.assertIs(getattr(composition, name), getattr(import_module('flashtrustfulrsi.' + module), name))
        from flashtrustfulrsi.metrics.t1 import TransitionAudit
        from flashtrustfulrsi.metrics.t1.evolution_validity import TransitionAudit as MovedTransition
        from flashtrustfulrsi.protocols.study import BudgetArm, LoopReceipt
        from flashtrustfulrsi.protocols.studies import BudgetArm as MovedBudget, LoopReceipt as MovedReceipt

        self.assertIs(TransitionAudit, MovedTransition)
        self.assertIs(BudgetArm, MovedBudget)
        self.assertIs(LoopReceipt, MovedReceipt)
