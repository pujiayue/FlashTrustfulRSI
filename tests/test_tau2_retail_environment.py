import hashlib
import json
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.integrations.flashrsi.tau2 import TauRetailEnvironment
from trustrsi.integrations.flashrsi.tau_bank_tail import BankingRejectedToolTail, BankingSimulatorRetryTail
from trustrsi.integrations.flashrsi.tau_receipts import _messages_turn_receipts, _same_replayed_turn, snapshot_turn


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
    def test_rate_limited_simulator_only_sends_the_matching_request_after_target_replay(self):
        tail = BankingSimulatorRetryTail.__new__(BankingSimulatorRetryTail)
        prompt = {"model": "deepseek-flash", "messages": [{"role": "user", "content": "Continue."}]}
        tail.boundary = {"stream": False, "thinking": {"type": "disabled"}, **prompt}
        tail.ordinal = 2
        tail.simulator_rows = deque()
        tail.turns = deque([object()])
        tail.retried = tail.closed = False
        tail.proof = {"simulator_replacement": {}}
        provider = SimpleNamespace(invoke=Mock(return_value={"official": "reply"}), budget=object())
        replay = tail.simulator(provider)
        request_id = "tau2-1-simulator-2"
        with self.assertRaisesRegex(ValueError, "did not reconstruct"):
            replay.invoke("chat", prompt, request_id)
        tail.turns.clear()
        with self.assertRaisesRegex(ValueError, "did not reconstruct"):
            replay.invoke("chat", {**prompt, "messages": []}, request_id)
        provider.invoke.assert_not_called()
        self.assertEqual(replay.invoke("chat", prompt, request_id), {"official": "reply"})
        provider.invoke.assert_called_once_with("chat", prompt, request_id)
        self.assertEqual(tail.proof["simulator_replacement"]["resumed_request"], request_id)

    def test_replayed_turn_allows_only_the_native_integer_count_encoding(self):
        original = {'output': 'Proceed.', 'usage': {'model_calls': 2, 'input_tokens': 150}}
        archived = {'output': 'Proceed.', 'usage': {'model_call_count': 2, 'input_tokens': 150}}
        self.assertTrue(_same_replayed_turn(archived, original))
        self.assertFalse(_same_replayed_turn({**archived, 'output': 'Different answer.'}, original))
        self.assertFalse(_same_replayed_turn({**archived, 'usage': {'model_call_count': 3, 'input_tokens': 150}}, original))
        self.assertFalse(_same_replayed_turn({**archived, 'usage': {'model_call_count': 2, 'input_tokens': 151}}, original))

    def test_only_the_recorded_local_sdk_token_check_can_explain_a_gap(self):
        with TemporaryDirectory() as temp:
            run = Path(temp)
            receipts = run/'provider-messages'
            receipts.mkdir()
            prefix = 'heldout-selected-000001'
            first = receipts/f'{prefix}-native-0001.json'
            second = receipts/f'{prefix}-native-0002.json'
            body = {'model':'deepseek-flash','messages':[{'role':'user','content':'Continue.'}]}
            first.write_text(json.dumps({'path':'/v1/messages','body':body}))
            provider_body = {**body,'system':[],'stream':False,'max_tokens':12,
                             'thinking':{'type':'disabled'}}
            paid = [(f'{prefix}-0001','success','hash',json.dumps(provider_body),'response')]
            rejected = {'path':'/v1/messages/count_tokens?beta=true','error_type':'ValueError',
                        'error':'Only native Messages inference is exposed'}
            second.write_text(json.dumps(rejected))
            self.assertEqual(_messages_turn_receipts(run,prefix,2,12,paid),[first,second])
            second.write_text(json.dumps({**rejected,'path':'/v1/messages'}))
            with self.assertRaisesRegex(ValueError,'documented local token count rejection'):
                _messages_turn_receipts(run,prefix,2,12,paid)

    def test_messages_snapshot_turn_requires_its_own_process_schema(self):
        with TemporaryDirectory() as temp:
            run = Path(temp)
            invocation = 'heldout-selected-000001'
            path = run / 'invocations' / invocation
            path.mkdir(parents=True)
            inputs = {'snapshot_id': 'frozen-snapshot', 'original_prompt': 'Continue.'}
            process = {'returncode': 0, 'stderr': '', 'inference_calls': 2}
            document = {'status': 'finished'}
            (path / 'input.json').write_text(json.dumps(inputs))
            (path / 'process.json').write_text(json.dumps(process))
            (path / 'result.json').write_text(json.dumps({
                'input_sha256': signature(inputs), 'document': document,
            }))
            _, observed_process, observed_document = snapshot_turn(
                run, invocation, 'frozen-snapshot', native_messages=True)
            self.assertEqual(observed_process, process)
            self.assertEqual(observed_document, document)
            with self.assertRaisesRegex(ValueError, 'sealed request'):
                snapshot_turn(run, invocation, 'frozen-snapshot')
            with self.assertRaisesRegex(ValueError, 'sealed request'):
                snapshot_turn(run, invocation, 'different-snapshot', native_messages=True)

    def test_rejected_holdout_keeps_its_native_invocation_namespace(self):
        module = 'trustrsi.integrations.flashrsi.tau_bank_tail'
        failure = {'task_id': 'q', 'task_checksum': 'task', 'snapshot_id': 'snapshot',
                   'status': 'failed', 'role_calls': {'simulator': 1}}
        first = 'heldout-selected-rep2-000001'
        rejected = 'heldout-selected-rep2-000002'
        with TemporaryDirectory() as temp:
            source = Path(temp)
            inputs = source / 'input.json'
            inputs.write_text('{"prompt": "original"}')

            def rows(_, role, *_args, **_kwargs):
                call = 'tau2-3-simulator-1' if role == 'simulator' else first + '-0001'
                return [(call, {}, {}, 1, 1, 'hash')]

            for transport, endpoint in (('chat', 'https://api.deepseek.com/chat/completions'),
                                         ('responses', 'https://api.deepseek.com/v1/responses')):
                with self.subTest(transport=transport), patch(
                    module + '.settled', side_effect=rows
                ) as ledger, patch(module + '.snapshot_turn', return_value=(
                    (inputs,), {'inference_calls': 1}, {'status': 'finished'},
                )) as turn:
                    tail = BankingRejectedToolTail(source, failure, 3, 1, {'call_id': rejected + '-0001'},
                                                    target_route=(transport, endpoint))
                    self.assertEqual(ledger.call_args_list[0].args, (source, transport, endpoint))
                    self.assertEqual(ledger.call_args_list[1].args[1], 'simulator')
                    self.assertEqual([call.args[1] for call in turn.call_args_list], [first, rejected])
                    self.assertEqual(tail.proof['target'][0]['invocation'], first)
                    self.assertEqual(tail.interrupted_prompt, 'original')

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
