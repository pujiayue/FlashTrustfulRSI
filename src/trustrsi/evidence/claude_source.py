"""Reuse the settled Messages turns of a verified native source interruption."""

from collections import Counter
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import re
import sqlite3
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


def _working_directory(request):
    for block in request['system']:
        text = block.get('text', '')
        if text.startswith('# Environment\nYou have been invoked in the following environment:'):
            (root,) = re.findall(r'Primary working directory: (/tmp/flashrsi-claude-code-[\w-]+)/work\n', text)
            return root + '/work'
    raise ValueError('Native source request lacks its own disposable root')


def canonical_request(request):
    """Ignore identifiers minted for the isolated Claude process."""
    body = deepcopy(request)
    root = _working_directory(body).removesuffix('/work')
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
                    r'\A(Base directory for this skill: )/tmp/checkout-[a-z0-9_]+(/skills/[\w-]+)\n',
                    r'\1<native skill checkout>\2\n', block['text'])
    return body


class _ReplayClaudeSource:
    canonical = staticmethod(canonical_request)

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
            actual = self.canonical(body)
            if actual != request:
                fields = sorted(key for key in actual.keys() | request.keys() if actual.get(key) != request.get(key))
                raise ValueError('Native Claude source request diverged in ' + ', '.join(fields))
            self.restored.append({'call_id': name, 'request_sha256': checksum})
            write_json(output / 'continued-source-turns.json', {**self.receipt, 'reused': self.restored})
            return deepcopy(reply)

        return SimpleNamespace(budget=provider.budget, db=provider.db, invoke=invoke)


class ClaudeBackgroundTail(_ReplayClaudeSource):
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

class _TruncatedSourceTurn(_ReplayClaudeSource):
    @staticmethod
    def canonical(request):
        workspace = _working_directory(request)
        body = canonical_request(request)
        for block in body["system"]:
            if block.get("type") == "text":
                block["text"] = re.sub(r"(?m)^Today's date is [0-9]{4}-[0-9]{2}-[0-9]{2}\.$",
                                       "Today's date is <sandbox date>.", block["text"])
        for message in body["messages"]:
            if message["role"] != "assistant" or not isinstance(message["content"], list):
                continue
            for block in message["content"]:
                if (block.get("type"), block.get("name")) == ("tool_use", "Glob"):
                    if block["input"].get("path") == workspace:
                        block["input"]["path"] = "<current native workspace>"
        return body

    def __init__(self, run, turns, stopped, checksum, *, answer_style):
        self.invocation = "source-000001"
        self.expected = [(name, self.canonical(body), response, digest_)
                         for name, body, response, _, _, digest_ in turns]
        self.boundary = self.canonical(stopped)
        self.workspace = _working_directory(stopped)
        self.answer_style = answer_style
        self.receipt = {"source": str(run), "rejected_request": f"{self.invocation}-{len(turns) + 1:04d}",
                        "request_sha256": checksum, "reason": "official Messages max_tokens"}
        self.restored = []
        self.resumed = False
        self.ready = Event()

    def transport(self, provider, output):
        def finish(protocol, body, request_id):
            if not self.resumed:
                if self.canonical(body) != self.boundary:
                    raise ValueError("The native Messages request changed at the output limit")
                last = body["messages"][-1]
                if last["role"] != "user" or not isinstance(last["content"], list):
                    raise ValueError("Expected the original user-side tool results")
                message = {**last, "content": [*last["content"], {"type": "text", "text": (
                    f"Finish this math problem now. Give a brief justification and the requested {self.answer_style} answer. "
                    "Do not start another tool call or repeat the analysis."
                )}]}
                body = {**body, "messages": [*body["messages"][:-1], message], "tool_choice": {"type": "none"}}
                write_json(output / "continued-source-output.json", {**self.receipt, "reused": self.restored})
            return provider.invoke(protocol, body, request_id=request_id)

        transport = super().transport(SimpleNamespace(budget=provider.budget, db=provider.db, invoke=finish), output)

        def replay(protocol, body, request_id=None):
            reply = transport.invoke(protocol, body, request_id=request_id)
            if not self.resumed:
                for block in reply["content"]:
                    if (block.get("type"), block.get("name")) == ("tool_use", "Glob"):
                        if block["input"].get("path") != self.workspace:
                            raise ValueError("Archived Glob is outside its disposable workspace")
                        block["input"]["path"] = _working_directory(body)
            return reply

        return SimpleNamespace(budget=provider.budget, db=provider.db, invoke=replay)


class ClaudeSourcePrefix:
    """Bind one sealed source rollout to the native Claude Code retry."""
    archived_claude_source = True
    replay_worker_invocations = False

    def remaining_budget(self, budget):
        return replace(budget, **{key: getattr(budget, key) - used for key, used in self.usage.items()})

    def take(self, output, payload):
        if output.name in self.tails:
            candidate = {**payload, "config": {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}}
            if self.used:
                raise ValueError("The sealed native source invocation was already consumed")
            if candidate != self.inputs:
                fields = sorted(key for key in candidate.keys() | self.inputs.keys()
                                if key not in candidate or key not in self.inputs or candidate[key] != self.inputs[key])
                raise ValueError("Native source task or seed changed before replay in " + ", ".join(fields))
            self.used = True

    def bind(self, runtime):
        return runtime

    def worker_transport(self, provider):
        return provider

    def verify_history(self, directory):
        if not self.used or not self.tail.resumed:
            raise ValueError("The original Claude Code turn was not resumed")
        write_json(directory / "continued-claude-source.json", {**self.tail.receipt, "reused": self.tail.restored})


class ClaudeMathOutputPrefix(ClaudeSourcePrefix):
    """Replay verified tool turns before a truncated first native math answer."""

    PROFILES = {
        "aime_claude_output_prefix": ("aime", "rrsi", ("Skill", "Glob")),
        "reasoning_claude_output_prefix": ("evoagentbench-reasoning-subset", "ahe", ("Skill",)),
    }

    def __init__(self, binding, recipe, image, upstream, profile):
        from .invocation_prefix import settled_spend, signature

        benchmark, method, expected_tools = self.PROFILES[profile]
        interrupted_call = len(expected_tools) + 1
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = json.loads(manifest.read_bytes())
        invocation = run / "invocations/source-000001"
        status = json.loads((run / "status.json").read_bytes())
        if (
            set(binding) != {"directory", "manifest_sha256", profile}
            or digest(manifest) != binding["manifest_sha256"]
            or (old["source"]["name"], old["algorithm"]["name"], old["harness"]) != (benchmark, method, "claude_code")
            or old["scope"] != "development_only" or old["formal_data_used"] or old["runs_formal_eval"]
            or old["model"] != "deepseek-flash" or old["image"] != image or old["upstream_commit"] != upstream
            or old.get("resume_from") or old.get("invocation_prefix")
            or old.get("environments") or status["status"] != "failed"
            or (run / "trust/selection.json").exists()
            or list((run / "invocations").iterdir()) != [invocation]
            or any(old.get(key) != value for key, value in recipe.items() if key != "invocation_prefix")
        ):
            raise ValueError("Expected the original first AIME Claude Code source interruption")
        self.inputs, process, result = (json.loads((invocation / field).read_bytes()) for field in (
            "input.json", "process.json", "result.json",
        ))
        rejected = f"{invocation.name}-{interrupted_call:04d}"
        turns = tuple(settled(run, "messages", MESSAGES_URL, witnessed_rejection=rejected))
        database = run / "provider-messages/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            failed, = db.execute(
                "SELECT call_id,status,request,response,request_hash FROM calls WHERE status!='success'"
            ).fetchall()
        identifier, state, raw, response, checksum = failed
        request, response = json.loads(raw), json.loads(response)
        if (
            result["input_sha256"] != signature(self.inputs) or self.inputs["editing"]
            or process["returncode"] or process["inference_calls"] != interrupted_call or result["document"]["status"] != "error"
            or identifier != rejected or state != "invalid_response" or request["model"] != "deepseek-flash"
            or response["model"] != "deepseek-flash" or response["stop_reason"] != "max_tokens"
            or response["usage"]["output_tokens"] != request["max_tokens"]
            or [row[0] for row in turns] != [f"{invocation.name}-{i:04d}" for i in range(1, interrupted_call)]
            or tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
        ):
            raise ValueError("Expected the complete settled prefix followed by the archived output truncation")
        for _, _, reply, *_ in turns:
            validate_message(reply)
        tools = tuple(block["name"] for _, _, reply, *_ in turns
                      for block in reply["content"] if block["type"] == "tool_use")
        if tools != expected_tools:
            raise ValueError("Original math prefix contains unexpected native tools")
        self.tail = _TruncatedSourceTurn(
            run, turns, request, checksum, answer_style="numerical" if benchmark == "aime" else "final",
        )
        self.tails = {invocation.name: self.tail}
        self.used = False
        self.spent = settled_spend(run, interrupted_call)
        from trustrsi.deepseek_debug import ledger_status

        ledger = ledger_status(database.parent)
        self.usage = {"requests": interrupted_call, "input_tokens": ledger["accounted_input"],
                      "output_tokens": ledger["accounted_output"]}
