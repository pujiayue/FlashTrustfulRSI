"""Reconstruct an interrupted Banking episode from settled target and simulator turns."""

from collections import deque
from contextlib import closing
from copy import deepcopy
import json
import re
import sqlite3
from types import SimpleNamespace

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_http_interruption
from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL

from .tau_receipts import snapshot_turn


_CHAT = 'https://api.deepseek.com/chat/completions'
_RETRY_NOTE = (
    '\n\nThe previous target reply was rejected before any tool ran because it named an undeclared tool. '
    'Continue from the current dialogue. Use only the available tools or give the user a direct response.'
)


class _BankingEpisodeWindow:
    retry_note = _RETRY_NOTE

    def __init__(self, source, receipt, episode, first_turn, last, rejection, *, role_stem='source',
                 target_route=('chat', _CHAT), rejected_state='invalid_response', simulator_rejection=None):
        self.task_id = receipt['task_id']
        self.task_checksum = receipt['task_checksum']
        self.snapshot = receipt['snapshot_id']
        self.turns = deque()
        self.proof = {'target': [], 'simulator': []}
        self.closed = receipt['status'] == 'completed'
        self.receipt = receipt
        if first_turn >= last or receipt['role_calls'].get('judge', 0):
            raise ValueError('Expected recorded Banking target turns without judge inference')
        target = {}
        for row in settled(source, *target_route, witnessed_rejection=rejection, rejected_state=rejected_state):
            role = row[0].rsplit('-', 1)[0]
            stem, _, position = role.rpartition('-')
            if stem == role_stem and first_turn <= int(position) < last:
                target.setdefault(role, []).append(row)
        for number in range(first_turn, last):
            role = f'{role_stem}-{number:06d}'
            files, process, document = snapshot_turn(
                source, role, self.snapshot, native_messages=target_route[1] == MESSAGES_URL,
            )
            calls = target.pop(role)
            if (document['status'] != 'finished' or len(calls) != process['inference_calls']
                    or [row[0] for row in calls] != [f'{role}-{i:04d}' for i in range(1, len(calls)+1)]):
                raise ValueError('The partial Banking target turn lacks settled official evidence')
            prompt = self._prompt(files)
            self.turns.append((prompt, document))
            self.proof['target'].append({
                'invocation': role, 'requests': [row[-1] for row in calls],
                'files': {str(file.relative_to(source)): digest(file) for file in files}})
        if target:
            raise ValueError('Unexpected retained Banking target turn')
        prefix = f'tau2-{episode}-simulator-'
        self.simulator_rows = deque(row for row in settled(source, 'simulator', _CHAT,
                                                           witnessed_rejection=simulator_rejection,
                                                           rejected_state='http_error')
                                    if row[0].startswith(prefix))
        if (not self.simulator_rows or [row[0] for row in self.simulator_rows] !=
                [f'{prefix}{i}' for i in range(1, receipt['role_calls']['simulator']+1)]):
            raise ValueError('Missing original simulator turns for the interrupted Banking episode')
        self.retried = False
        self.used = False

    @property
    def verified_target_invocations(self):
        return tuple(row['invocation'] for row in self.proof['target'])

    def bind(self, runtime):
        async def run(agent, task):
            return await self.run(runtime, agent, task)

        return run

    @staticmethod
    def _prompt(files):
        path, = (p for p in files if p.name == 'input.json')
        record = json.loads(path.read_bytes())
        return record.get('original_prompt', record['prompt'])

    def simulator(self, provider):
        def invoke(protocol, body, request_id):
            if not self.simulator_rows:
                if self.closed:
                    raise ValueError('The sealed Banking simulator transcript is exhausted')
                if not self.retried:
                    raise ValueError('The Banking episode diverged before the rejected target turn')
                return provider.invoke(protocol, body, request_id)
            call, original, reply, _, _, checksum = self.simulator_rows[0]
            current = {'stream': False, 'thinking': {'type': 'disabled'}, **body}
            if (protocol != 'chat' or request_id.rsplit('-', 2)[-2:] != call.rsplit('-', 2)[-2:]
                    or current != original):
                raise ValueError('The Banking simulator prompt differs from the sealed request')
            self.simulator_rows.popleft()
            self.proof['simulator'].append({'original_call': call, 'request_sha256': checksum})
            return deepcopy(reply)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    async def run(self, runtime, agent, task):
        if (task.task_id, task.metadata['task_checksum'], agent.snapshot.id) != (
                self.task_id, self.task_checksum, self.snapshot):
            raise ValueError('The interrupted Banking episode changed task or snapshot')

        async def run_turn(prompt):
            if self.turns:
                original, record = self.turns[0]
                if prompt != original:
                    raise ValueError('The Banking target prompt differs from the sealed turn')
                self.turns.popleft()
                return native_adapter.records.decode(
                    {key: value for key, value in record.items() if key != 'task'}, task=None)
            if self.closed:
                raise ValueError('A completed Banking episode cannot issue another target request')
            if not self.retried:
                if self.simulator_rows or prompt != self.interrupted_prompt:
                    raise ValueError('The Banking simulator did not reach the original rejected turn')
                self.retried = True
                prompt += self.retry_note
            return await agent.run(prompt)

        target = SimpleNamespace(name=agent.name, snapshot=agent.snapshot, run=run_turn)
        options = {"simulator_override": self.simulator}
        if self.closed:
            def no_judge(*args, **kwargs):
                raise ValueError('A sealed Banking episode cannot issue a new judge request')
            options["judge_override"] = SimpleNamespace(invoke=no_judge, budget=SimpleNamespace(per_call_output=1))
        result = await runtime(target, task, **options)
        if self.turns or self.simulator_rows or (not self.closed and not self.retried):
            raise ValueError('The Banking continuation did not consume every settled observation')
        if self.closed:
            verdict = native_adapter.records.encode(result)["messages"][-1]
            if result.status != "finished" or any(self.receipt.get(key) != value for key, value in verdict.items()):
                raise ValueError('The reconstructed Banking verdict differs from its original receipt')
        self.used = True
        return result


class BankingRejectedToolTail(_BankingEpisodeWindow):
    def __init__(self, source, failure, episode, first_turn, rejection, *, target_route=('chat', _CHAT),
                 retry_note=_RETRY_NOTE):
        invocation, _, count = rejection['call_id'].rpartition('-')
        role_stem, _, ordinal = invocation.rpartition('-')
        if count != '0001':
            raise ValueError('The rejected Banking tool must be the first request of its turn')
        super().__init__(source, failure, episode, first_turn, int(ordinal), rejection['call_id'],
                         role_stem=role_stem, target_route=target_route,
                         rejected_state=rejection.get('state', 'invalid_response'))
        self.retry_note = retry_note
        files, _, _ = snapshot_turn(source, invocation, self.snapshot,
                                   expected_errors=({'error_type': 'TransportError', 'calls': 1},))
        self.interrupted_prompt = self._prompt(files)
        self.proof['replaced_request'] = rejection['call_id']


class BankingClosedEpisode(_BankingEpisodeWindow):
    def __init__(self, source, receipt, episode, first_turn, last, rejected_call):
        if (receipt['status'] != 'completed' or receipt['needs_judge'] or receipt['timeout']
                or receipt['child_exit'] or receipt['inference_failures']):
            raise ValueError('Expected a complete independently scored Banking episode')
        super().__init__(source, receipt, episode, first_turn, last, rejected_call)
        self.proof['expected_reward'] = receipt['reward']


class BankingSimulatorRetryTail(_BankingEpisodeWindow):
    """Resume the simulator's first rate-limited request after the observed dialogue."""

    def __init__(self, source, failure, episode, role, rejected):
        provider = source/'provider-simulator/deepseek-debug.sqlite3'
        receipt = verified_http_interruption(provider, rejected, _CHAT)
        self.ordinal = failure['role_calls']['simulator'] + 1
        if receipt['http_status'] != 429 or rejected != f'tau2-{episode}-simulator-{self.ordinal}':
            raise ValueError('The next Banking simulator request does not match its historical rate limit')
        with closing(sqlite3.connect(provider.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            (raw,) = db.execute('SELECT request FROM calls WHERE call_id=?', (rejected,)).fetchone()
        self.boundary = json.loads(raw)
        invocations = sorted(p for p in (source/'invocations').glob(role+'-*')
                             if re.fullmatch(re.escape(role)+r'-[0-9]{6}', p.name))
        if not invocations or [p.name for p in invocations] != [
                f'{role}-{i:06d}' for i in range(1, len(invocations)+1)]:
            raise ValueError('The stopped Banking simulator lacks a contiguous target history')
        super().__init__(source, failure, episode, 1, len(invocations)+1, None,
                         role_stem=role, simulator_rejection=rejected)
        self.proof['simulator_replacement'] = {'replaced_request': rejected, **receipt}

    def simulator(self, provider):
        previous = super().simulator(provider)

        def invoke(protocol, body, request_id):
            if not self.simulator_rows and not self.retried:
                current = {'stream': False, 'thinking': {'type': 'disabled'}, **body}
                if (self.turns or protocol != 'chat' or current != self.boundary
                        or request_id.rsplit('-', 2)[-2:] != ['simulator', str(self.ordinal)]):
                    raise ValueError('The simulator did not reconstruct the sealed Banking request')
                self.retried = True
                self.proof['simulator_replacement']['resumed_request'] = request_id
            return previous.invoke(protocol, body, request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)
