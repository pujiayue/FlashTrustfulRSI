"""Verify and rebase the disposable paths of archived native Codex requests."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from itertools import groupby
import json
import re
import sqlite3

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import verified_http_interruption
from trustrsi.provider import write_json

from .responses import validate_response


_NATIVE_CODEX_SKILL_PATH = (r'(\(file: /tmp/cache/flashrsi/codex/)flashrsi-codex-[a-z0-9_]{8}'
                            r'(/codex/skills/\.system/[a-z0-9-]+/SKILL\.md\))')
_NATIVE_CODEX_TASK = r'/tmp/(?:cache/flashrsi/codex/)?flashrsi-codex-[a-z0-9_]{8}/task'
_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'


def initial_codex_request_hash(request):
    """Hash the first model request, excluding only native per-process identities."""
    request = deepcopy(request)
    items = request['input']
    if ('client_metadata' in request or not re.fullmatch(_UUID, request.get('prompt_cache_key', ''))
            or [item.get('role') for item in items] != ['developer', 'user', 'user']
            or any(item.get('type') != 'message' or not re.fullmatch('msg_' + _UUID, item.get('id', ''))
                   for item in items)):
        raise ValueError('Expected an initial native Codex model request')
    request.pop('prompt_cache_key')
    for item in items:
        item.pop('id')
    developer, environment = (item['content'] for item in items[:2])
    skills = [part for part in developer if part.get('type') == 'input_text'
              and part.get('text', '').startswith('<skills_instructions>\n')]
    if (len(skills) != 1 or len(environment) != 1 or environment[0].get('type') != 'input_text'
            or not environment[0]['text'].startswith('<environment_context>\n')):
        raise ValueError('Expected the native skill and environment sections')
    _, cwd = CodexResponseArchive._environment_identity(request)
    if not re.fullmatch(_NATIVE_CODEX_TASK, cwd):
        raise ValueError('Unexpected Codex task root')
    skill, = skills
    skill['text'] = re.sub(_NATIVE_CODEX_SKILL_PATH, r'\1<native cache>\2', skill['text'])
    environment[0]['text'] = re.sub(re.escape(cwd) + r'(?=[</])', '<native task>', environment[0]['text'])
    return sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def pin_codex_date(bundle, date):
    """Restore a witnessed date in a disposable Codex runtime copy."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date):
        raise ValueError("Expected a native Codex date")
    adapter = bundle / "flashrsi/agents/codex/_python.py"
    code = adapter.read_text()
    model = '            settings["model"] = config["llm"]["model_name"]'
    if code.count(model) != 1:
        raise ValueError("Codex temporary runtime date binding changed")
    adapter.write_text(code.replace(model, model + f'\n            settings["_current_date"] = {date!r}', 1))


_UNDECLARED_RESPONSES_TOOLS = {
    "undeclared_apply_patch": "apply_patch",
    "undeclared_banking_clock": "get_current_time",
}


class CodexResponseArchive:
    """Match every Responses request to the official ledger, in call order."""

    def __init__(self, run, invocation, cap, *, rejected_call=None, rejection="balance", previous=None,
                 pending_native_request=None):
        if pending_native_request and (rejected_call or previous):
            raise ValueError("An unbilled Codex request requires a single settled prefix")
        if previous and (previous.invocation != invocation or previous.entries[-1][1] is not None
                         or rejection != "undeclared_apply_patch"):
            raise ValueError("The resumed Codex archive must replace the same rejected request")
        self.entries = list(previous.entries[:-1]) if previous else []
        self.position = 0
        self.observed_task_root = None
        self.native_input_sizes = (None, None)
        self.witnesses = []
        self.sessions = {}
        self.invocation = invocation
        if rejection not in {"balance", "max_output_tokens", *_UNDECLARED_RESPONSES_TOOLS} or (
            rejection != "balance" and not rejected_call
        ):
            raise ValueError("Unknown Codex recovery boundary")
        endpoint = "https://api.deepseek.com/v1/responses"
        ledger = run / "provider-responses/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
            (setting,) = db.execute("SELECT value FROM settings").fetchone()
            origin = json.loads(setting)
            if origin["endpoint"] != endpoint or origin["model"] != "deepseek-flash":
                raise ValueError("Expected the original official DeepSeek Responses ledger")
            rows = db.execute(
                "SELECT call_id,status,request_hash,request,response,error FROM calls "
                "WHERE call_id LIKE ? ORDER BY call_id", (invocation + "-%",),
            )
            for call, state, checksum, request, response, error in rows:
                if (call != f"{invocation}-{len(self.entries)+1:04d}"
                        or checksum != sha256((endpoint + "\0" + request).encode()).hexdigest()):
                    raise ValueError("Unexpected Codex request sequence or checksum")
                saved = json.loads(request)
                if saved["model"] != "deepseek-flash":
                    raise ValueError("Unexpected Codex request model")
                if call == rejected_call:
                    if rejection == "balance":
                        interrupted = verified_http_interruption(ledger, call, endpoint)
                        if state != "http_error" or interrupted["http_status"] != 402:
                            raise ValueError("Expected the archived balance failure")
                    elif rejection == "max_output_tokens":
                        original = json.loads(response)
                        if (
                            state != "invalid_response"
                            or error != "ValueError: Incomplete or unexpected official Responses receipt"
                            or original["object"] != "response" or original["model"] != saved["model"]
                            or original["status"] != "incomplete" or original.get("error")
                            or original["incomplete_details"] != {"reason": "max_output_tokens"}
                            or cap != saved["max_output_tokens"] or original["usage"]["output_tokens"] != cap
                        ):
                            raise ValueError("Expected an archived Responses output truncation")
                    else:
                        original = json.loads(response)
                        validate_response(original)
                        tools = [item for tool in saved["tools"] for item in tool.get("tools", [tool])]
                        offered = {tool["name"] for tool in tools}
                        proposed = {
                            item["name"] for item in original["output"]
                            if item["type"] in ("function_call", "custom_tool_call")
                        }
                        expected = {_UNDECLARED_RESPONSES_TOOLS[rejection]}
                        if (state != "invalid_response" or error != "ValueError: Returned tool was not declared by native Codex"
                                or proposed - offered != expected
                                or (rejection == "undeclared_banking_clock" and proposed != expected)):
                            raise ValueError("Expected the sealed response with its undeclared tool")
                    reply = None
                else:
                    if state != "success":
                        raise ValueError("Unexpected pending or rejected Codex request")
                    reply = json.loads(response)
                    validate_response(reply)
                self.entries.append((saved, reply, checksum))
        if not self.entries or (rejected_call and self.entries[-1][1] is not None):
            raise ValueError("Missing complete Codex request prefix")
        if pending_native_request:
            path = ledger.parent / f"{invocation}-{len(self.entries) + 1:04d}-native.json"
            if pending_native_request.resolve() != path.resolve() or path.is_symlink():
                raise ValueError("Expected the original unbilled Codex request")
            request = json.loads(path.read_bytes())
            if request["model"] != "deepseek-flash" or request["store"] is not False:
                raise ValueError("Unexpected unbilled Codex model contract")
            request.pop("client_metadata", None)
            self.entries.append(({**request, "max_output_tokens": cap, "stream": False}, None, digest(path)))
        self.original_date, self.original_task_root = self._environment_identity(self.entries[0][0])
        for request, answer, _ in self.entries:
            if answer is None:
                continue
            date, root = self._environment_identity(request)
            if date != self.original_date or (not previous and root != self.original_task_root):
                raise ValueError("Codex archive changed its frozen execution environment")
            for item in answer['output']:
                self._rebase_workdir(item, root, '<native task>')

    @staticmethod
    def _environment_identity(request):
        environments = [
            content["text"]
            for item in request["input"] if item.get("role") == "user"
            for content in item.get("content", ()) if content.get("type") == "input_text"
            and content["text"].startswith("<environment_context>\n")
        ]
        (environment,) = environments
        (date,) = re.findall(r'<current_date>([0-9]{4}-[0-9]{2}-[0-9]{2})</current_date>', environment)
        (root,) = re.findall(r'<cwd>([^<]+)</cwd>', environment)
        return date, root

    def pin_clock(self, bundle):
        """Restore the recorded date in this disposable runtime copy."""
        pin_codex_date(bundle, self.original_date)

    def bind_transport(self, directory, send, *, source=None, resume_request=None, native_input_sizes=None,
                       runtime_invocation=None):
        """Serve verified old replies and release only the new request at the boundary."""
        if self.entries[-1][1] is not None:
            raise ValueError("Expected one missing Codex request")
        if native_input_sizes is not None:
            self.native_input_sizes = native_input_sizes
        runtime_invocation = runtime_invocation or self.invocation
        boundary = f"{runtime_invocation}-{len(self.entries):04d}"

        def replay(protocol, body, request_id=None):
            if self.position < len(self.entries):
                turn = self.position + 1
                if request_id != f"{runtime_invocation}-{turn:04d}":
                    raise ValueError("Unexpected request before the archived Codex boundary")
                original_request = f"{self.invocation}-{turn:04d}"
                reply = self.invoke(protocol, body, original_request)
                witness = {**self.witnesses[-1], "reused_model_reply": reply is not None}
                if source is not None:
                    witness["source"] = str(source)
                if original_request != request_id:
                    witness["source_request_id"] = original_request
                write_json(directory / f"{request_id}-archived.json", witness)
                if reply is not None:
                    return reply
                if resume_request is not None:
                    body = resume_request(body)
            elif (protocol != "responses" or not isinstance(request_id, str)
                  or not request_id.startswith(runtime_invocation + "-") or request_id <= boundary):
                raise ValueError("Repeated or unexpected request after the sealed Codex prefix")
            return send(protocol, body, request_id=request_id)

        return replay

    @staticmethod
    def _rebase_workdir(item, current, replacement):
        raw = item.get('arguments', '')
        if item.get('type') != 'function_call' or 'flashrsi-codex-' not in raw:
            return item
        arguments = json.loads(raw)
        # Codex can list its own disposable task directory explicitly while
        # also passing it as workdir. Other shell text must stay verbatim.
        references = 2 if arguments.get('cmd') == f'ls -la {current} /workspace 2>/dev/null' else 1
        if (
            not current or not replacement or item['name'] != 'exec_command'
            or arguments.get('workdir') != current
            or raw.count(current) != references
            or 'flashrsi-codex-' in raw.replace(current, '', references)
        ):
            raise ValueError('Replay can only restore the archived tool working directory')
        return {**item, 'arguments': raw.replace(current, replacement, references)}

    @staticmethod
    def _rebase_session(item, aliases):
        if item.get('type') != 'function_call' or item.get('name') != 'write_stdin':
            return item
        raw = item['arguments']
        original = str(json.loads(raw)['session_id'])
        if original not in aliases:
            raise ValueError('Codex tool did not refer to a matched native process session')
        pattern = r'("session_id"\s*:\s*)' + re.escape(original) + r'(?=\s*[,}])'
        arguments, count = re.subn(pattern, lambda m: m[1] + str(aliases[original]), raw)
        if count != 1:
            raise ValueError('Unexpected native process session argument')
        return {**item, 'arguments': arguments}

    def _match_sessions(self, expected, actual):
        def running_sessions(doc):
            commands = {i['call_id'] for i in doc['input'] if i.get('type') == 'function_call'
                        and i.get('name') in ('exec_command', 'write_stdin')}
            return {
                item['call_id']: match[1]
                for item in doc['input']
                if item.get('type') == 'function_call_output' and item.get('call_id') in commands
                and (match := re.search(r'(?m)^Process running with session ID (\d+)$', item['output']))
            }

        archived, observed = running_sessions(expected), running_sessions(actual)
        if archived.keys() != observed.keys():
            raise ValueError('Native command did not enter the same process state')
        for call in archived:
            old, new = archived[call], observed[call]
            if self.sessions.get(old, new) != new or any(
                k != old and v == new for k, v in self.sessions.items()
            ):
                raise ValueError('Native process sessions do not match one-to-one')
            self.sessions[old] = new
        for body, sessions, reverse in (
            (expected, archived, {}),
            (actual, observed, {v: k for k, v in self.sessions.items()}),
        ):
            body['input'] = [
                self._rebase_session(item, reverse) if reverse else item for item in body['input']
            ]
            for item in body['input']:
                id_ = sessions.get(item.get('call_id'))
                if item.get('type') == 'function_call_output' and id_:
                    item['output'] = item['output'].replace(
                        'Process running with session ID ' + id_,
                        'Process running with session ID ' + reverse.get(id_, id_), 1,
                    )

    @staticmethod
    def _is_workbook_read(call):
        return call.get('name') == 'exec_command' and json.loads(call['arguments']).get('cmd', '').startswith(
            'python /workspace/environment/tool.py workbook_read ',
        )

    @staticmethod
    def _normalize_workbook_read_counters(items, commands):
        key = 'remaining_read_or_edit_operations'
        token_count = re.compile(r'(?m)^Original token count: \d+$')
        for is_output, group in groupby(items, key=lambda item: item.get('type') == 'function_call_output'):
            if not is_output:
                continue
            reads = []
            for item in group:
                call = commands.get(item.get('call_id'))
                if call is None or not CodexResponseArchive._is_workbook_read(call):
                    continue
                header, _, body = item.get('output', '').partition('\nOutput:\n')
                if not token_count.search(header):
                    continue
                try:
                    result = json.loads(body)
                except json.JSONDecodeError:
                    continue
                if isinstance(result, dict) and isinstance(result.get('cells'), dict) and not result.keys() - {'cells', key}:
                    value = result.pop(key, None)
                    if value is None or (type(value) is int and 0 <= value <= 12):
                        reads.append((item, header, result, value))
            values = sorted(value for _, _, _, value in reads if value is not None)
            if len(reads) < 2 or not values:
                continue
            # Near the allowance threshold, a different read may first receive the same counter.
            values.extend([None] * (len(reads) - len(values)))
            for (item, header, result, _), value in zip(reads, values, strict=True):
                if value is not None:
                    result[key] = value
                item['output'] = (token_count.sub('Original token count: <read group>', header)
                                  + '\nOutput:\n' + json.dumps(result, ensure_ascii=False))

    @staticmethod
    def _normalize_command_output(call, output, root, *, request_size=None):
        output = re.sub(r'\AChunk ID: [0-9a-f]+\nWall time: [0-9]+(?:\.[0-9]+)? seconds\n',
                        '<native command receipt>\n', output, count=1)
        command = json.loads(call['arguments']).get('cmd') if call.get('name') == 'exec_command' else None
        if command == 'ps -ef | rg python | head':
            header, separator, body = output.partition('\nOutput:\n')
            errors = sorted(body.splitlines())
            if separator and errors == [
                '/usr/bin/bash: line 1: ps: command not found',
                '/usr/bin/bash: line 1: rg: command not found',
            ]:
                # The two failed commands in the shell pipeline report independently.
                output = header + separator + '\n'.join(errors) + ('\n' if body.endswith('\n') else '')
        if request_size is not None and CodexResponseArchive._is_workbook_read(call):
            output = re.sub(r'(<openpyxl\.worksheet\.formula\.ArrayFormula object at )0x[0-9a-f]+(?=>)',
                            r'\1<runtime address>', output)
        if (root and command == 'ls -la <native task> /workspace 2>/dev/null'
                and f'\nOutput:\n{root}:\n' in output and '\n\n/workspace:\n' in output):
            output = output.replace(f'\nOutput:\n{root}:\n', '\nOutput:\n<native task>:\n', 1)
            output = re.sub(r'(?m)^Original token count: \d+(?=\nOutput:$)', 'Original token count: <listing>', output)
            output = re.sub(
                r'(?m)^([d-][rwxst-]{9}\s+\d+\s+(?:nobody\s+nogroup|root\s+root)\s+\d+\s+)'
                r'[A-Z][a-z]{2}\s+\d{1,2}\s+(?:\d{2}:\d{2}|\d{4})(?= \S+$)',
                r'\1<listing mtime>', output,
            )
            if request_size is not None:
                listing, workspace = output.split('\n\n/workspace:\n', 1)
                workspace = re.sub(
                    rf'(?m)^(-rw-r--r--\s+1 root root )\b{request_size}\b(?= <listing mtime> request\.json$)',
                    r'\1<verified input size>', workspace, count=1,
                )
                output = '\n\n/workspace:\n'.join((listing, workspace))
        return output.replace(root + '/', '<native task>/') if root else output

    @staticmethod
    def _normalize_scratch_listing(output, root):
        """Ignore creation times for the private task directory and its parent."""
        output = output.replace(root + '\n', '<native task>\n')
        return re.sub(
            r'(?m)^(d[rwxst-]{9}\s+\d+\s+nobody\s+nogroup\s+\d+\s+)'
            r'[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}(?= \.{1,2}$)',
            r'\1<directory time>', output,
        )

    def invoke(self, protocol, body, request_id=None):
        if (protocol != "responses" or self.position == len(self.entries)
                or request_id != f"{self.invocation}-{self.position + 1:04d}"):
            raise ValueError("Unexpected request before the archived Codex boundary")
        expected,answer,original_sha=self.entries[self.position]
        _, archived_root = self._environment_identity(expected)
        actual = {**deepcopy(body), "stream": False, "max_output_tokens": expected["max_output_tokens"]}
        actual.pop('client_metadata',None)
        # The previous transport kept the native session cache key. Compare model inputs,
        # tools, instructions and every decoding option exactly; only this cache tag may vary.
        expected = deepcopy(expected)
        for d in (actual,expected):d.pop('prompt_cache_key',None)
        # Native request-local IDs on *new user/developer messages* are opaque.
        # Compare all role text and original tool call/output IDs verbatim.
        for d in (expected,actual):
            d['input']=[{k:v for k,v in item.items() if k!='id'} if item.get('type')=='message'
                and item.get('role') in ('user','developer') and re.fullmatch(r'msg_[0-9a-f-]{36}', item.get('id',''))
                else {k:v for k,v in item.items() if k!='id'} if item.get('type')=='function_call_output'
                and re.fullmatch(r'fco_[0-9a-f-]{36}',item.get('id','')) else item for item in d['input']]
        # The native CLI prints bundled skill paths from its per-run cache directory.
        # The skill name, description and every task-bearing message stay exact.
        skills = _NATIVE_CODEX_SKILL_PATH
        native_task = _NATIVE_CODEX_TASK + r'(?=[</])'
        task_roots = {
            match[1]
            for item in actual['input'] if item.get('role') == 'user'
            for section in item.get('content', ()) if section.get('type') == 'input_text'
            and section.get('text', '').startswith('<environment_context>\n')
            for match in re.finditer(r'<cwd>([^<]+)</cwd>', section['text'])
        }
        if task_roots:
            (observed_root,) = task_roots
            if not re.fullmatch(native_task.removesuffix('(?=[</])'), observed_root):
                raise ValueError("Unexpected Codex task root")
            if self.observed_task_root not in (None, observed_root):
                raise ValueError('Native replay workspace changed')
            self.observed_task_root = observed_root
        for d in (expected, actual):
            for index, item in enumerate(d['input']):
                if item.get('type') == 'message' and item.get('role') == 'developer':
                    d['input'][index] = {**item, 'content': [
                        {**content, 'text': re.sub(skills, r'\1<native cache>\2', content['text'])}
                        if content.get('type') == 'input_text' else content for content in item['content']
                    ]}
                if item.get('type') == 'message' and item.get('role') == 'user':
                    d['input'][index] = {**item, 'content': [
                        {**content, 'text': re.sub(native_task, '<native task>', content['text'])}
                        if content.get('type') == 'input_text'
                        and content.get('text', '').startswith('<environment_context>\n') else content
                        for content in item['content']
                    ]}
        views = ((actual, self.observed_task_root), (expected, archived_root))
        for (d, root), request_size in zip(views, self.native_input_sizes, strict=True):
            normalization = {} if request_size is None else {"request_size": request_size}
            d['input'] = [self._rebase_workdir(item, root, '<native task>') for item in d['input']]
            commands = {i.get('call_id'): i for i in d['input'] if i.get('type') == 'function_call'
                        and i.get('name') in ('exec_command', 'write_stdin')}
            for item in d['input']:
                if item.get('type') == 'function_call_output' and item.get('call_id') in commands:
                    item['output'] = self._normalize_command_output(
                        commands[item['call_id']], item['output'], root, **normalization,
                    )
            if request_size is not None:
                self._normalize_workbook_read_counters(d['input'], commands)
        self._match_sessions(expected, actual)
        if actual != expected:
            raise ValueError(f"Codex request differs from the sealed archive at {request_id}")
        def checksum(obj):
            return sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        self.witnesses.append({'sequence':self.position+1,'stored_request_sha256':original_sha,
            'expected_normalized_sha256':checksum(expected),'observed_normalized_sha256':checksum(actual),
            'response_sha256':checksum(answer)})
        self.position+=1
        if answer is None:
            return None
        return {**answer, 'output': [
            self._rebase_session(
                self._rebase_workdir(item, archived_root, self.observed_task_root),
                self.sessions,
            )
            for item in answer['output']
        ]}
