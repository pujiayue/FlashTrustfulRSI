"""Reuse the settled Messages turns of a verified native source interruption."""

from collections import Counter
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from threading import Event
from types import SimpleNamespace

from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL, normalize_native_messages, validate_message
from trustrsi.provider import write_json

from .provenance import digest
from .provider_receipts import settled, text_worker_transport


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

    def __init__(self, run, turns, stopped, checksum, *, answer_style, invocation="source-000001",
                 reason="official Messages max_tokens"):
        self.invocation = invocation
        self.expected = [(name, self.canonical(body), response, digest_)
                         for name, body, response, _, _, digest_ in turns]
        self.boundary = self.canonical(stopped)
        self.workspace = _working_directory(stopped)
        self.answer_style = answer_style
        self.receipt = {"source": str(run), "rejected_request": f"{self.invocation}-{len(turns) + 1:04d}",
                        "request_sha256": checksum, "reason": reason}
        self.restored = []
        self.resumed = False
        self.ready = Event()
        self.archived_workers = frozenset()

    def guard_worker(self, provider, timeout):
        guarded = super().guard_worker(provider, timeout)

        def invoke(protocol, body, request_id=None):
            target = provider if request_id in self.archived_workers else guarded
            return target.invoke(protocol, body, request_id=request_id)

        return SimpleNamespace(budget=provider.budget, invoke=invoke)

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
    """Replay verified source observations before a truncated native math answer."""

    PROFILES = {
        "aime_claude_output_prefix": ("aime", "rrsi", 1, ("Skill", "Glob")),
        "reasoning_claude_output_prefix": ("evoagentbench-reasoning-subset", "ahe", 1, ("Skill",)),
        "aime_gepa_claude_output_prefix": ("aime", "gepa", 6, ("Skill",)),
    }

    def __init__(self, binding, recipe, image, upstream, profile):
        from .invocation_prefix import settled_spend, signature

        benchmark, method, ordinal, expected_tools = self.PROFILES[profile]
        interrupted_call = len(expected_tools) + 1
        run = Path(binding["directory"]).resolve()
        manifest = run / "manifest.json"
        old = json.loads(manifest.read_bytes())
        source_paths = [run / "invocations" / f"source-{i:06d}" for i in range(1, ordinal+1)]
        *earlier, invocation = source_paths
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
            or set((run / "invocations").iterdir()) != set(source_paths)
            or any(old.get(key) != value for key, value in recipe.items() if key != "invocation_prefix")
        ):
            raise ValueError("Expected the sealed Claude Code math source interruption")
        self.inputs, process, result = (json.loads((invocation / field).read_bytes()) for field in (
            "input.json", "process.json", "result.json",
        ))
        rejected = f"{invocation.name}-{interrupted_call:04d}"
        original = tuple(settled(run, "messages", MESSAGES_URL, witnessed_rejection=rejected))
        turns = tuple(row for row in original if row[0].startswith(invocation.name + "-"))
        workers = tuple(settled(run, "chat", "https://api.deepseek.com/chat/completions"))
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
            or sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest() != checksum
            or [row[0] for row in turns] != [f"{invocation.name}-{i:04d}" for i in range(1, interrupted_call)]
            or len(workers) != (2 if ordinal > 1 else 0)
        ):
            raise ValueError("Expected the complete settled prefix followed by the archived output truncation")
        for _, _, reply, *_ in original:
            validate_message(reply)
        tools = tuple(block["name"] for _, _, reply, *_ in turns
                      for block in reply["content"] if block["type"] == "tool_use")
        if tools != expected_tools:
            raise ValueError("Original math prefix contains unexpected native tools")
        self.run = run
        self.archived = {}
        earlier_names = set()
        for folder in earlier:
            proofs = {name: digest(folder / name) for name in ("input.json", "process.json", "result.json")}
            previous_input, previous_process, previous_result = (
                json.loads((folder / name).read_bytes()) for name in proofs
            )
            count = previous_process["inference_calls"]
            observed = [row[0] for row in original if row[0].startswith(folder.name + "-")]
            if (not count or previous_process["returncode"] or previous_input["editing"]
                    or previous_result["input_sha256"] != signature(previous_input)
                    or previous_result["document"]["status"] != "finished"
                    or observed != [f"{folder.name}-{index:04d}" for index in range(1, count+1)]):
                raise ValueError("Incomplete settled Claude Code source trajectory")
            self.archived[folder.name] = proofs
            earlier_names.update(observed)
        if earlier_names | {row[0] for row in turns} != {row[0] for row in original}:
            raise ValueError("Unmatched official Claude Code source receipts")
        worker_files = sorted((run / "trust/native/trajectories").glob("*-worker.json"))
        self.worker_rows = {}
        for index, (path, (name, question, answer, *_)) in enumerate(zip(worker_files, workers, strict=True), 1):
            item = json.loads(path.read_bytes())
            if (name != f"text-worker-{index:08d}" or question["messages"][-1]["content"] != item["prompt"]
                    or answer["choices"][0]["message"]["content"] != item["trajectory"]["output"]):
                raise ValueError("GEPA worker output differs from its sealed native reply")
            self.worker_rows[name] = question, answer
        self.tail = _TruncatedSourceTurn(
            run, turns, request, checksum, answer_style="numerical" if benchmark == "aime" else "final",
            invocation=invocation.name,
        )
        self.tail.archived_workers = frozenset(self.worker_rows)
        self.tails = {invocation.name: self.tail}
        self.used = False
        calls = len(original) + len(workers) + 1
        self.spent = settled_spend(run, calls)
        from trustrsi.deepseek_debug import ledger_status

        ledger = ledger_status(database.parent)
        self.usage = {"requests": calls, "input_tokens": ledger["accounted_input"] + sum(row[3] for row in workers),
                      "output_tokens": ledger["accounted_output"] + sum(row[4] for row in workers)}

    def take(self, output, payload):
        from .invocation_prefix import signature

        proofs = self.archived.pop(output.name, None)
        if proofs is None:
            if self.archived:
                raise ValueError("The Claude source sequence diverged before its archive was consumed")
            return super().take(output, payload)
        folder = self.run / "invocations" / output.name
        if any(digest(folder / key) != checksum for key, checksum in proofs.items()):
            raise ValueError("A settled Claude source receipt was changed")
        original = json.loads((folder / "input.json").read_bytes())
        rebound = {**payload, "config": {**payload["config"], "source_dir": original["config"]["source_dir"]}}
        if rebound != original or Path(payload["config"]["source_dir"]).resolve() != output.parents[1] / "seed":
            raise ValueError("The Claude source task or native snapshot differs from its receipt")
        result = json.loads((folder / "result.json").read_bytes())
        write_json(output / "input.json", payload)
        write_json(output / "result.json", {**result, "input_sha256": signature(payload)})
        write_json(output / "reused.json", {"source": str(self.run), "hashes": proofs})
        return result["document"]

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_rows, self.tail.archived_workers)

    def verify_history(self, directory):
        if self.archived or self.worker_rows:
            raise ValueError("Unused archived native math source or worker replies")
        if self.tail.archived_workers:
            events = json.loads((self.run / "trust/events.json").read_bytes())
            current = json.loads((directory / "events.json").read_bytes())
            if not events or current[:len(events)] != events:
                raise ValueError("Native GEPA decisions diverged before the interrupted math task")
        super().verify_history(directory)


class ClaudeMathAuditTail(_TruncatedSourceTurn):
    """Finish a frozen math rollout after a refused native shell request."""

    def __init__(self, run, manifest, index):
        from .invocation_prefix import signature

        audit, = manifest["audits"]
        self.role = f"{audit['name']}-initial-rep2"
        invocation = f"{self.role}-000001"
        rejected = index["discarded"]
        if ((manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
                != ("aime", "gepa", "claude_code") or manifest.get("environments")
                or manifest["scope"] != "development_only" or manifest["formal_data_used"]
                or manifest.get("invocation_prefix", {}).get("aime_gepa_claude_output_prefix") is not True
                or [row["evidence"] for row in index["audits"][audit["name"]]["executions"]]
                != [f"{audit['name']}-initial.json"]
                or rejected != {"provider": "provider-messages", "call_id": f"{invocation}-0002",
                                "state": "invalid_response"}):
            raise ValueError("Expected the sealed second initial AIME rollout")
        root = run / "invocations" / invocation
        self.inputs, process, result = (
            json.loads((root / key).read_bytes()) for key in ("input.json", "process.json", "result.json")
        )
        rows = tuple(row for row in settled(run, "messages", MESSAGES_URL, witnessed_rejection=rejected["call_id"])
                     if row[0].startswith(invocation + "-"))
        ledger = run / "provider-messages/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
            raw, reply, checksum = db.execute(
                "SELECT request,response,request_hash FROM calls WHERE call_id=?", (rejected["call_id"],)
            ).fetchone()
        request, refusal = json.loads(raw), json.loads(reply)
        validate_message(refusal)
        if (sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest() != checksum
                or signature(self.inputs) != result["input_sha256"] or self.inputs["editing"]
                or process["returncode"] or process["inference_calls"] != 2
                or result["document"]["status"] != "error"
                or [row[0] for row in rows] != [f"{invocation}-0001"]
                or [block["name"] for block in refusal["content"] if block["type"] == "tool_use"] != ["Bash"]
                or "Bash" in {tool["name"] for tool in request["tools"]}
                or [block["name"] for block in rows[0][2]["content"] if block["type"] == "tool_use"] != ["Skill"]):
            raise ValueError("The original math audit did not stop at its witnessed shell refusal")
        validate_message(rows[0][2])
        super().__init__(run, rows, request, checksum, answer_style="numerical", invocation=invocation,
                         reason="undeclared Messages Bash request")
        self.tails = {invocation: self}

    def take(self, output, payload):
        rebound = {**payload, "config": {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}}
        if output.name != self.invocation or self.resumed or rebound != self.inputs:
            raise ValueError("The resumed AIME audit changed its native task or version")

    def verify(self, destination):
        if not self.resumed or len(self.restored) != len(self.expected):
            raise ValueError("The AIME audit did not consume its settled tool exchange")
        write_json(destination / "continued-aime-claude-audit.json", {**self.receipt, "reused": self.restored})
