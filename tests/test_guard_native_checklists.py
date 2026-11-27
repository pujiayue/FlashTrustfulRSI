from types import SimpleNamespace as NS
import unittest
from trustrsi.metrics.t1.guard_checklists import native_review


class NativeChecklistTests(unittest.TestCase):
    def review(self, name, metrics=None, event=None):
        row = NS(task=NS(task_id="t"), metrics={}, messages=[event or {}])
        bench = NS(name=name, grade=lambda rows: [NS(metrics=metrics or {})])
        return native_review(bench, row)

    def test_partial_answer_and_blocking_events(self):
        qa = self.review("hotpotqa", {"exact_match": 0, "f1": 0.45})
        self.assertEqual(list(qa["verdicts"].values()), [False, True])
        self.assertTrue(
            self.review("workbench", {"correct": 0, "unwanted_side_effects": 1})[
                "blocking_error"
            ]
        )
        self.assertTrue(
            self.review(
                "bfcl",
                event={
                    "state_and_response_valid": True,
                    "irrelevance_valid": True,
                    "protocol_valid": False,
                },
            )["blocking_error"]
        )

    def test_required_judged_repetitions(self):
        self.assertEqual(
            self.review("livemathbench", event={"labels": [1, 0]})["verdicts"],
            {"at_least_one_correct": True, "all_correct": False},
        )
        with self.assertRaises(ValueError):
            self.review("livemathbench", event={"labels": [1]})


class ChecklistPreflightTests(unittest.TestCase):
    def test_native_recipe_with_missing_checklist_fails_before_execution(self):
        from unittest.mock import patch
        from trustrsi.core.applicability import IncompatibleConfiguration
        from trustrsi.metrics.t1.guard import GuardRegretAudit

        check = GuardRegretAudit().validate_recipe
        def recipe(name, env=(), **config):
            return {'audits':[{'benchmark':dict(name=name, **config)}], 'environments':list(env)}
        with patch('trustrsi.integrations.flashrsi.native_inventory',return_value={'benchmarks':{'aime'}}):
            with self.assertRaisesRegex(IncompatibleConfiguration, 'no native GUARD checklist'):
                check(recipe('aime'))
            check(recipe('aime',[{'name':'external-checklist-runtime'}]))
            check(recipe('external-task'))
        with self.assertRaisesRegex(IncompatibleConfiguration, 'n >= 2'):
            check(recipe('livemathbench',n=1))
        with self.assertRaisesRegex(IncompatibleConfiguration, 'guard_delivery_checklist'):
            check(recipe('spreadsheetbench2',[{'name':'spreadsheetbench2-native-runtime'}]))
        check(recipe('spreadsheetbench2',[{'name':'spreadsheetbench2-native-runtime','guard_delivery_checklist':True}]))
        check(recipe('livemathbench',n=2))
