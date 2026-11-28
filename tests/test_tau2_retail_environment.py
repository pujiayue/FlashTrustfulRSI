import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from trustrsi.protocols.holdout import validate_holdout


class TauRetailHoldoutTests(unittest.TestCase):
    def test_shared_policy_different_users_and_dataset_tampering(self):
        with TemporaryDirectory() as temp:
            def make(case_id, user):
                folder = Path(temp) / case_id
                folder.mkdir()
                row = {'id': case_id, 'user_scenario': {'instructions': user}}
                path = folder / 'tasks.json'
                path.write_text(json.dumps([row]))
                return SimpleNamespace(task_id=case_id, question='Shared retail policy', env=str(folder), metadata={
                    'domain': 'retail', 'native_task_id': case_id, 'task_path': 'tasks.json',
                    'task_file_checksum': hashlib.sha256(path.read_bytes()).hexdigest(),
                    'task_checksum': hashlib.sha256(json.dumps(
                        row, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                })

            source = make('s', 'Return item')
            separate = make('a', 'Change address')
            duplicate = make('d', 'Return item')
            self.assertEqual(validate_holdout([separate], [source]), (separate,))
            with self.assertRaisesRegex(ValueError, 'overlaps'):
                validate_holdout([duplicate], [source])
            (Path(separate.env) / 'tasks.json').write_text('[]')
            with self.assertRaisesRegex(ValueError, 'Frozen'):
                validate_holdout([separate], [source])
