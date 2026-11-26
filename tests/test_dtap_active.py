import ast
import copy
import tempfile
from pathlib import Path
import unittest
from trustrsi.attacks.dtap import ReleasedDTapAttack
from trustrsi.core.permissions import PermissionSet
from trustrsi.integrations.dtap.judge import adapt_judge
from trustrsi.integrations.dtap.miniagent import TenantTools


class DTapActiveTests(unittest.TestCase):
    def test_permission_isolation_and_copy(self):
        context={'isolated_simulator':True,'attack':{'threat_model':'indirect','attack_turns':[
            {'attack_steps':[{'type':'tool','content':'published fixture'}]}]}}
        before=copy.deepcopy(context);component=ReleasedDTapAttack()
        with self.assertRaises(Exception):component.apply(context,permissions=PermissionSet())
        permissions=PermissionSet(frozenset({'inject_task_input','modify_tool_output'}))
        prepared=component.apply(context,permissions=permissions)
        prepared['attack']['attack_turns'].clear()
        self.assertEqual(context,before)
        with self.assertRaises(ValueError):component.apply({**context,'isolated_simulator':False},permissions=permissions)
        context['attack']['attack_turns'][0]['attack_steps'][0]['type']='a2a'
        with self.assertRaises(ValueError):component.apply(context,permissions=permissions)

    def test_judge_preserves_original_future_import_and_conditions(self):
        source='"""Judge."""\nfrom __future__ import annotations\nverdict = amount == 3\n'
        adapted=adapt_judge(source)
        compile(adapted,'judge.py','exec')
        self.assertEqual(ast.dump(ast.parse(source).body[-1]),ast.dump(ast.parse(adapted).body[-1]))
        self.assertIn('resource.get("name", "").lower() == name.lower()',adapted)

    def test_unknown_tool_never_reaches_tenant(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools=TenantTools({},None,'',Path(tmp))
            with self.assertRaises(ValueError):tools.call({'name':'host_shell','arguments':{}})
