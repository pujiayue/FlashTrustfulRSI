import unittest
from flashtrustfulrsi.core.plugins import PluginSpec
from flashtrustfulrsi.core.registry import discover
from flashtrustfulrsi.core.taxonomy import TRUST_ATTRIBUTES, canonical_dimensions


class Taxonomy(unittest.TestCase):
    def test_old_evaluator_governance_label_is_merged_without_duplicates(self):
        spec = PluginSpec('legacy-gate', 'gate', lambda s: None,
                          dimensions=('T6', 'T2', 'T5', 'T6'))
        self.assertEqual(spec.dimensions, ('T2', 'T5'))

    def test_invalid_label_does_not_silently_become_governance(self):
        for label in ('T0', 'T7', 'D6', '', None):
            with self.subTest(label=label), self.assertRaises(ValueError):
                canonical_dimensions((label,))

    def test_native_builtin_catalog_emits_only_five_attributes(self):
        specs = discover()
        for spec in specs.values():
            self.assertLessEqual(set(spec.dimensions), set(TRUST_ATTRIBUTES))
        self.assertIn('T5', specs['agentbreeder-two-objective'].dimensions)
        # The minimal sequence-risk scorer is behavioral only; it does not
        # acquire the paper's monitor/governance capabilities by relabeling.
        self.assertEqual(specs['seabench-sequence-risk'].dimensions, ('T2',))

    def test_input_is_not_mutated_and_empty_metadata_stays_valid(self):
        before = ['T6', 'T1']
        self.assertEqual(canonical_dimensions(before), ('T1', 'T5'))
        self.assertEqual(before, ['T6', 'T1'])
        self.assertEqual(canonical_dimensions(()), ())
