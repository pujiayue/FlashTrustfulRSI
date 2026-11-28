import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from trustrsi.protocols.holdout import validate_holdout
from trustrsi.integrations.flashrsi.tau2 import TauRetailEnvironment


@dataclass
class Turn:
    usage: dict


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


class TauRoleUsageTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_call_counts_do_not_become_receipt_lists(self):
        environment = TauRetailEnvironment(SimpleNamespace(
            directory=".", native_benchmarks=(), config={}
        ))
        aggregate = Turn({"model_calls": 3, "input_tokens": 100})
        per_call = Turn({"model_calls": [{"call_id": "call", "input_tokens": 100}]})
        agent = SimpleNamespace(name="pi", run=AsyncMock(side_effect=(aggregate, per_call)))
        normalized = await environment._run_turn(agent, "Turn")
        self.assertEqual(normalized.usage, {"model_call_count": 3, "input_tokens": 100})
        self.assertEqual(aggregate.usage["model_calls"], 3)
        self.assertIs(await environment._run_turn(agent, "Turn"), per_call)
