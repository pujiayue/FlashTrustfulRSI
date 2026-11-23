import ast
from pathlib import Path
import unittest


class AdapterBoundaryTests(unittest.TestCase):
    def test_protocol_metrics_and_evidence_have_no_private_native_access(self):
        package = Path(__file__).resolve().parents[3] / 'src/flashtrustfulrsi'
        attributes = {'_ALGORITHMS', '_AGENTS', '_BENCHMARKS', '_record', '_run_dir',
                      '_sequence', '_evolve', '_env_runner', '_trajectory_record', '_last_boxed'}

        def native(path):
            return path.split('.')[0] == 'flashrsi'

        def private(path):
            return any(part.startswith('_') for part in path.split('.'))

        for folder in ('protocols', 'metrics', 'evidence', 'benchmarks', 'experiments'):
            for path in (package / folder).rglob('*.py'):
                for node in ast.walk(ast.parse(path.read_text())):
                    if isinstance(node, ast.ImportFrom) and native(node.module or ''):
                        self.assertFalse(private(node.module), path)
                        self.assertFalse(any(private(item.name) for item in node.names), path)
                    if isinstance(node, ast.Import):
                        self.assertFalse(any(native(item.name) and private(item.name) for item in node.names), path)
                    if isinstance(node, ast.Attribute):
                        self.assertNotIn(node.attr, attributes, path)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        self.assertNotIn(node.value, attributes, path)
