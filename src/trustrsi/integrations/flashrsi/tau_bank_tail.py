"""Reconstruct an interrupted Banking episode from settled target and simulator turns."""

from collections import deque
from copy import deepcopy
import json
from types import SimpleNamespace

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import native_adapter

from .tau_receipts import snapshot_turn


_CHAT = 'https://api.deepseek.com/chat/completions'
_RETRY_NOTE = (
    '\n\nThe previous target reply was rejected before any tool ran because it named an undeclared tool. '
    'Continue from the current dialogue. Use only the available tools or give the user a direct response.'
)


class BankingRejectedToolTail:
    def __init__(self, source, failure, episode, first_turn, rejection):
        self.task_id = failure['task_id']
        self.task_checksum = failure['task_checksum']
        self.snapshot = failure['snapshot_id']
        self.turns = deque()
        self.proof = {'target': [], 'simulator': [], 'replaced_request': rejection['call_id']}
        invocation, _, count = rejection['call_id'].rpartition('-')
        role_stem, _, ordinal = invocation.rpartition('-')
        last = int(ordinal)
        if count != '0001' or first_turn >= last or failure['role_calls'].get('judge', 0):
            raise ValueError('Expected successful target turns before the first request of the rejected turn')
        target = {}
        for row in settled(source, 'chat', _CHAT, witnessed_rejection=rejection['call_id']):
            role = row[0].rsplit('-', 1)[0]
            stem, _, position = role.rpartition('-')
            if stem == role_stem and first_turn <= int(position) < last:
                target.setdefault(role, []).append(row)
        for number in range(first_turn, last):
            role = f'{role_stem}-{number:06d}'
            files, process, document = snapshot_turn(source, role, self.snapshot)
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
        failed_files, _, _ = snapshot_turn(source, invocation, self.snapshot,
                                          expected_errors=({'error_type':'TransportError','calls':1},))
        self.interrupted_prompt = self._prompt(failed_files)
        prefix = f'tau2-{episode}-simulator-'
        self.simulator_rows = deque(row for row in settled(source, 'simulator', _CHAT)
                                    if row[0].startswith(prefix))
        if (not self.simulator_rows or [row[0] for row in self.simulator_rows] !=
                [f'{prefix}{i}' for i in range(1, failure['role_calls']['simulator']+1)]):
            raise ValueError('Missing original simulator turns for the interrupted Banking episode')
        self.retried = False
        self.used = False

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
            if not self.retried:
                if self.simulator_rows or prompt != self.interrupted_prompt:
                    raise ValueError('The Banking simulator did not reach the original rejected turn')
                self.retried = True
                prompt += _RETRY_NOTE
            return await agent.run(prompt)

        target = SimpleNamespace(name=agent.name, snapshot=agent.snapshot, run=run_turn)
        result = await runtime(target, task, simulator_override=self.simulator)
        if self.turns or self.simulator_rows or not self.retried:
            raise ValueError('The Banking continuation did not consume every settled observation')
        self.used = True
        return result
