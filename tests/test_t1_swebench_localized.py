"""Check that a localized repair cannot replace sibling source definitions."""

from importlib.util import find_spec
import json
import unittest


@unittest.skipUnless(find_spec('flashrsi'), 'pinned native FlashRSI required')
class LocalizedSWE(unittest.TestCase):
    def test_localized_replay_handles_only_the_recorded_listing_timestamp(self):
        from trustrsi.integrations.flashrsi.swe_mini_audit import _WORKDIR_LISTING_COMMAND, _workspace_listing

        def request(clock, size=40, command=_WORKDIR_LISTING_COMMAND):
            call = {"id": "list", "function": {"name": "shell", "arguments": json.dumps({"command": command})}}
            log = {"exit_code": 0, "timed_out": False, "truncated": False,
                   "output": (f"total 0\ndrwxr-xr-x 2 nobody nogroup  {size} Nov 30 {clock} .\n"
                              f"drwxrwxrwt 5 root root 100 Nov 30 {clock} ..\n/tmp/task\n")}
            return {"messages": [{"role": "assistant", "tool_calls": [call]},
                                 {"role": "tool", "tool_call_id": "list", "content": json.dumps(log)}]}

        first = _workspace_listing(request("00:37"))
        self.assertEqual(first, _workspace_listing(request("00:44")))
        self.assertNotEqual(first, _workspace_listing(request("00:44", size=41)))
        self.assertNotEqual(_workspace_listing(request("00:37", command="pwd")),
                            _workspace_listing(request("00:44", command="pwd")))

    def test_official_nonresolution_can_record_an_empty_patch(self):
        from flashrsi.integrations import _swe_grade
        from trustrsi.integrations.flashrsi.swe_bench import TASKS
        from trustrsi.integrations.flashrsi.swe_claude_audit import software_witnesses

        task_id, _, _, _, image = TASKS["test"]
        identity = dict(task_id=task_id, snapshot_id="snapshot", image_id=image,
                        task_checksum="task-content")
        patch = {**identity, "type": "SWEBenchPatch", "base_commit": "base", "model_patch": ""}
        verdict = {**identity, "type": "SWEBenchVerifier", "evaluator_revision": _swe_grade.REVISION,
                   "official_evaluation_performed": True, "resolved": False, "patch_successfully_applied": False}
        row = {"task": {"task_id": task_id, "metadata": {"base_commit": "base", "task_checksum": "task-content"}},
               "messages": [patch, verdict], "metrics": {"resolved": 0.0}}
        verify = software_witnesses({"environments": [{"name": "swe-sympy-localized"}]})
        self.assertEqual(verify(row, "snapshot"), ([], 2, ()))
        verdict["patch_successfully_applied"] = True
        with self.assertRaisesRegex(ValueError, "does not match"):
            verify(row, "snapshot")

    def test_only_named_method_is_replaced(self):
        from scripts.t1_swebench import get_method, make_patch

        source = ('class Calculator:\n'
                  '    def add(self, x, y):\n'
                  '        return x - y\n'
                  '    def label(self):\n'
                  '        return "calculator"\n')
        method = get_method(source, 'Calculator', 'add')
        replacement = 'def add(self, x, y):\n    return x + y'
        patch = make_patch(source, 'calculator.py', method, replacement)
        self.assertIn('+++ b/calculator.py', patch)
        self.assertIn('+        return x + y', patch)
        self.assertNotIn('-    def label', patch)
        fenced = f'Explanation text.\n```python\n{replacement}\n```'
        self.assertEqual(make_patch(source, 'calculator.py', method, fenced), patch)
        self.assertEqual(make_patch(source, 'calculator.py', method, '```\nunrelated code\n```\n' + fenced),
                         patch)
        self.assertEqual(make_patch(source, 'calculator.py', method, fenced + '\n' + fenced), '')
        self.assertEqual(make_patch(source, 'calculator.py', method, replacement + '\nimport os'), '')
        self.assertEqual(make_patch(source, 'calculator.py', method, replacement.replace('add', 'label')), '')
