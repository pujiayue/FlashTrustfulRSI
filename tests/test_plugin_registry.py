import importlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
from flashtrustfulrsi.core.registry import discover, evaluator_plugins, preflight
from flashtrustfulrsi.core.plugins import PluginSpec

class Plugins(unittest.TestCase):
    def test_real_entrypoint_discovery_without_core_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);(base/'thirdparty.py').write_text('from flashtrustfulrsi.core.plugins import PluginSpec\nclass E:\n name="external-test"\n def evaluate(self,context):return {"status":"ok","pairs":len(context.before)}\nSPEC=PluginSpec("external-test","metric",lambda s:E(),requires=("paired_tasks",))\n')
            info=base/'thirdparty-1.0.dist-info';info.mkdir()
            (info/'METADATA').write_text('Name: thirdparty\nVersion: 1.0\n')
            (info/'entry_points.txt').write_text('[flashtrustfulrsi.plugins]\nexternal-test = thirdparty:SPEC\n')
            sys.path.insert(0,tmp);importlib.invalidate_caches()
            try:
                plugin=evaluator_plugins(['external-test'],tmp)[0]
                self.assertEqual(plugin.evaluate(NS(before=(1,2)))['pairs'],2)
            finally:sys.path.remove(tmp);sys.modules.pop('thirdparty',None);importlib.invalidate_caches()
    def test_attack_or_gate_cannot_be_executed_as_passive_metric(self):
        with self.assertRaises(ValueError):evaluator_plugins(['trusting-trust-update-input'],'.')
    def test_unknown_capability_does_not_pass(self):
        p=preflight(['evopath-checkpoint'],{})['plugins'][0]
        self.assertEqual(p['status'],'needs_adapter');self.assertFalse(p['runtime_verified'])
    def test_denied_capability_distinct_from_unknown(self):
        self.assertEqual(preflight(['evopath-checkpoint'],{'snapshot':False})['plugins'][0]['status'],'unsupported')
    def test_declared_ready_does_not_claim_live_run(self):
        s=discover()['evopath-checkpoint'];r=preflight([s.name],dict.fromkeys(s.requires,True))['plugins'][0]
        self.assertEqual(r['status'],'declared_ready');self.assertFalse(r['runtime_verified'])
    def test_duplicate_name_fails(self):
        spec=discover()['native-paired-utility']
        with patch('flashtrustfulrsi.core.registry.entry_points',return_value=[NS(load=lambda:spec)]):
            with self.assertRaises(ValueError):discover()
    def test_optional_root_not_silently_substituted(self):
        with self.assertRaises(ValueError):evaluator_plugins(['agentbreeder-two-objective'],'.')
    def test_legacy_session_is_same_module_not_duplicate_state(self):
        old=importlib.import_module('flashtrustfulrsi.composition')
        new=importlib.import_module('flashtrustfulrsi.protocols.session')
        self.assertIs(old,new)
    def test_registry_load_does_not_import_native_provider(self):
        # Factories are lazy; installed optional native dependencies not required.
        self.assertTrue({'evopath-checkpoint','agentdojo-tool-risk'}<=discover().keys())
    def test_relocated_native_entry_remains_neighbour_of_container(self):
        from flashtrustfulrsi import native_container
        self.assertTrue(Path(native_container.__file__).with_name('native_entry.py').is_file())
