"""Replay a complete chat prefix before retrying one explicitly rejected tool reply."""
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.provider import write_json
from .library_replay import normalized_message


class DeclaredToolChatReplay:
    def __init__(self, run, invocation, native, turns, limit):
        rejected = f'{invocation}-{turns:04d}'
        raw = verified_invalid_chat_reply(run / 'provider-chat/deepseek-debug.sqlite3', rejected)
        if raw is None:
            raise ValueError('Expected an authenticated rejected chat tool response')
        error, request, choice = raw
        allowed = {tool['function']['name'] for tool in request.get('tools', ())}
        proposed = {call['function']['name'] for call in choice['message'].get('tool_calls', ())}
        if (error != 'ValueError: Provider returned a tool outside the declared call contract'
                or choice['finish_reason'] != 'tool_calls' or not proposed - allowed
                or native['turns'] != turns or not 1 < turns <= limit
                or not native['stop_reason'].startswith('llm_error: ') or 'TransportError' not in native['stop_reason']
                or [normalized_message(m) for m in native['messages']]
                != [normalized_message(m) for m in request['messages']]):
            raise ValueError('Native target did not stop at its recorded undeclared tool')
        calls = settled(run, 'chat', 'https://api.deepseek.com/chat/completions', witnessed_rejection=rejected)
        self.replies = [c for c in calls if c[0].startswith(invocation + '-')]
        if [c[0] for c in self.replies] != [f'{invocation}-{i:04d}' for i in range(1, turns)]:
            raise ValueError('Missing or noncontiguous paid target prefix')
        self.request = request
        self.rejected = rejected
        self.invocation = invocation
        self.remaining = limit  # Replaying earlier native turns consumes their original turn slots.
        self.position = 0
        self.resumed = False
        self.reminder = 'The previous reply requested an undeclared tool and was not executed. Use only these declared tools: ' + ', '.join(sorted(allowed)) + '.'

    def bind(self, invoke, out):
        def relay(protocol, body, request_id=None):
            if self.resumed:
                return invoke(protocol, body, request_id=request_id)
            actual = {'stream': False, 'thinking': {'type': 'disabled'}, **body}
            if self.position < len(self.replies):
                name, request, reply, *_ = self.replies[self.position]
                if protocol != 'chat' or request_id != name or actual != request:
                    raise ValueError('Replayed target request or actual tool observation changed')
                self.position += 1
                return reply
            if protocol != 'chat' or request_id != self.rejected or actual != self.request:
                raise ValueError('The first missing target request changed')
            self.resumed = True
            write_json(out / 'continued-declared-tool.json', self.witness())
            return invoke(protocol, {**body, 'messages': [*body['messages'], {'role': 'user', 'content': self.reminder}]}, request_id=request_id)
        return relay

    def witness(self):
        return dict(original_rejection=self.rejected, old_provider_requests={c[0]:c[5] for c in self.replies},
                    new_model_calls_for_reused_requests=0, rejected_tool_executed=False,
                    transport_reminder=self.reminder)

    def verify_export(self, document):
        # Preserve the actual native document even if the new attempt fails.
        # The task environment still rejects unfinished targets; final success
        # is verified only after native grading and complete audit collection.
        if not self.resumed or self.position != len(self.replies):
            raise ValueError('The native target did not consume its witnessed prefix')
