"""Check that a localized repair cannot replace sibling source definitions."""

from importlib.util import find_spec
import unittest


@unittest.skipUnless(find_spec('flashrsi'), 'pinned native FlashRSI required')
class LocalizedSWE(unittest.TestCase):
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
