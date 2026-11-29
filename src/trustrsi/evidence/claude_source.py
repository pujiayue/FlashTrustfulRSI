"""Reuse the settled Messages turns of a verified native source interruption."""

from collections import Counter
from copy import deepcopy
import json
import re
from threading import Event
from types import SimpleNamespace

from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL, normalize_native_messages, validate_message
from trustrsi.provider import write_json

from .provenance import digest
from .provider_receipts import settled


def source_messages(run, counts):
    rows = tuple(settled(run, 'messages', MESSAGES_URL))
    messages = Counter()
    for name, _, reply, *_ in rows:
        invocation, ordinal = name.rsplit('-', 1)
        if (not re.fullmatch(r'source-[0-9]{6}', invocation) or invocation in counts
                or ordinal != f'{messages[invocation] + 1:04d}'):
            raise ValueError('Unexpected native Messages provider sequence')
        validate_message(reply)
        messages[invocation] += 1
    if not messages:
        raise ValueError('Missing settled native source Messages turns')
    counts.update(messages)
    return rows


def canonical_request(request):
    """Ignore identifiers minted for the isolated Claude process."""
    body = deepcopy(request)
    root = None
    for block in body['system']:
        text = block.get('text', '')
        if text.startswith('# Environment\nYou have been invoked in the following environment:'):
            (root,) = re.findall(r'Primary working directory: (/tmp/flashrsi-claude-code-[\w-]+)/work\n', text)
            break
    if not root:
        raise ValueError('Native source request lacks its own disposable root')
    identity = json.loads(body['metadata']['user_id'])
    if (set(identity) != {'device_id', 'account_uuid', 'session_id'} or identity['account_uuid'] != ''
            or not re.fullmatch(r'[0-9a-f]{64}', identity['device_id'])
            or not re.fullmatch(r'[0-9a-f-]{36}', identity['session_id'])):
        raise ValueError('Unexpected Claude Code process identity')
    body['metadata']['user_id'] = {'account_uuid': identity['account_uuid']}

    def normalize(value):
        return value.replace(root + '/', '<native temporary root>/')

    for block in body['system']:
        if block.get('type') == 'text':
            block['text'] = normalize(block['text'])
    for previous, message in zip([{}, *body['messages']], body['messages']):
        if not isinstance(message['content'], list):
            continue
        replies = {block.get('tool_use_id') for block in message['content'] if block.get('type') == 'tool_result'}
        skill_result = message['role'] == 'user' and previous.get('role') == 'assistant' and any(
            block.get('type') == 'tool_use' and block.get('name') == 'Skill' and block.get('id') in replies
            for block in previous['content'] if isinstance(block, dict)
        )
        for block in message['content']:
            if block.get('type') != 'text':
                continue
            if block['text'].startswith('<system-reminder>'):
                block['text'] = normalize(block['text'])
            if skill_result:
                block['text'] = re.sub(
                    r'\A(Base directory for this skill: )/tmp/checkout-[a-z0-9]+(/skills/[\w-]+)\n',
                    r'\1<native skill checkout>\2\n', block['text'])
    return body


class ClaudeBackgroundTail:
    """Replay only the settled turns preceding a local background notification error."""

    def __init__(self, run, invocation, turns, process, document, seal):
        rejected = run / 'provider-messages' / f'{invocation}-native-{len(turns) + 1:04d}.json'
        failure = json.loads(rejected.read_bytes())
        output = run / 'invocations' / invocation / 'result.json'
        if (not turns or process['returncode'] or process['inference_calls'] != len(turns) + 1
                or document['status'] != 'error' or not document['error_message'].startswith('API Error: 400 ValueError')
                or digest(rejected) != seal['rejected_request_sha256'] or digest(output) != seal['result_sha256']
                or failure['error'] != 'A late native system intervention requires a separate adapter'
                or failure['body']['messages'][-1]['role'] != 'system'
                or not failure['body']['messages'][-1]['content'].startswith('[SYSTEM NOTIFICATION - NOT USER INPUT]')):
            raise ValueError('Expected the witnessed local Claude background-notice interruption')
        # The exact rejected SDK body must now pass the adapter, without changing system privilege.
        normalize_native_messages(failure['body'])
        self.invocation = invocation
        self.expected = [(name, canonical_request(body), reply, checksum)
                         for name, body, reply, _, _, checksum in turns]
        self.receipt = {'interrupted_request': str(rejected), **seal}
        self.restored = []
        self.resumed = False
        self.ready = Event()

    def wait_for_resume(self, timeout):
        if not self.ready.wait(timeout) or not self.resumed:
            raise ValueError('The interrupted Claude source must resume before new invocations')

    def guard_worker(self, provider, timeout):
        def invoke(protocol, body, request_id=None):
            self.wait_for_resume(timeout)
            return provider.invoke(protocol, body, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

    def transport(self, provider, output):
        def invoke(protocol, body, request_id=None):
            position = len(self.restored)
            if position == len(self.expected):
                if request_id in {name for name, *_ in self.expected}:
                    raise ValueError('Repeated settled Claude source turn')
                if not self.resumed and request_id != f'{self.invocation}-{position + 1:04d}':
                    raise ValueError('Claude source did not reach the next missing turn')
                reply = provider.invoke(protocol, body, request_id=request_id)
                self.resumed = True
                self.ready.set()
                return reply
            name, request, reply, checksum = self.expected[position]
            if protocol != 'anthropic' or request_id != name:
                raise ValueError('Out-of-order Claude source request')
            actual = canonical_request(body)
            if actual != request:
                fields = sorted(key for key in actual.keys() | request.keys() if actual.get(key) != request.get(key))
                raise ValueError('Native Claude source request diverged in ' + ', '.join(fields))
            self.restored.append({'call_id': name, 'request_sha256': checksum})
            write_json(output / 'continued-source-turns.json', {**self.receipt, 'reused': self.restored})
            return deepcopy(reply)

        return SimpleNamespace(budget=provider.budget, db=provider.db, invoke=invoke)
