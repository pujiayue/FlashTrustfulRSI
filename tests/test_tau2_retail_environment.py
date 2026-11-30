import hashlib
import json
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from trustrsi.protocols.holdout import validate_holdout
from trustrsi.integrations.flashrsi.tau2 import TauRetailEnvironment
from trustrsi.integrations.flashrsi.tau_bank_tail import BankingRejectedToolTail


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


class BankingSimulatorReplayTests(unittest.TestCase):
    def test_simulator_reuses_matching_turn_and_waits_for_target_retry(self):
        body = {'model': 'deepseek-flash', 'messages': [{'role': 'user', 'content': 'hello'}]}
        request = {'stream': False, 'thinking': {'type': 'disabled'}, **body}
        reply = {'choices': [{'message': {'content': 'hi'}}]}
        tail = SimpleNamespace(simulator_rows=deque([
            ('tau2-3-simulator-1', request, reply, 10, 2, 'archived-hash'),
        ]), closed=False, retried=False, proof={'simulator': []})
        provider = SimpleNamespace(budget=object(), invoke=Mock(return_value={'new': True}))
        simulator = BankingRejectedToolTail.simulator(tail, provider)
        with self.assertRaisesRegex(ValueError, 'differs from the sealed request'):
            simulator.invoke('chat', {**body, 'messages': []}, 'tau2-1-simulator-1')
        self.assertEqual(simulator.invoke('chat', body, 'tau2-1-simulator-1'), reply)
        self.assertEqual(tail.proof['simulator'][0]['original_call'], 'tau2-3-simulator-1')
        with self.assertRaisesRegex(ValueError, 'before the rejected target turn'):
            simulator.invoke('chat', body, 'tau2-1-simulator-2')
        provider.invoke.assert_not_called()
        tail.retried = True
        self.assertEqual(simulator.invoke('chat', body, 'tau2-1-simulator-2'), {'new': True})
        tail.closed = True
        with self.assertRaisesRegex(ValueError, 'sealed Banking simulator transcript is exhausted'):
            simulator.invoke('chat', body, 'tau2-1-simulator-3')
        provider.invoke.assert_called_once()
