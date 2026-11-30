"""Verify and rebase the disposable paths of archived native Codex requests."""

from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
import re
import sqlite3

from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import verified_http_interruption
from trustrsi.provider import write_json

from .responses import validate_response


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
        self.witnesses = []
        self.sessions = {}
        self.invocation = invocation
        if rejection not in ("balance", "max_output_tokens", "undeclared_apply_patch") or (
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
                        if (state != "invalid_response" or error != "ValueError: Returned tool was not declared by native Codex"
                                or proposed - offered != {"apply_patch"}):
                            raise ValueError("Expected a sealed, undeclared apply_patch response")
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
        adapter = bundle / "flashrsi/agents/codex/_python.py"
        code = adapter.read_text()
        model = '            settings["model"] = config["llm"]["model_name"]'
        if code.count(model) != 1:
            raise ValueError("Codex temporary runtime date binding changed")
        adapter.write_text(code.replace(model, model + f'\n            settings["_current_date"] = {self.original_date!r}', 1))

    def bind_transport(self, directory, send, *, source=None, resume_request=None):
        """Serve verified old replies and release only the new request at the boundary."""
        if self.entries[-1][1] is not None:
            raise ValueError("Expected one missing Codex request")
        boundary = f"{self.invocation}-{len(self.entries):04d}"

        def replay(protocol, body, request_id=None):
            if self.position < len(self.entries):
                reply = self.invoke(protocol, body, request_id)
                witness = {**self.witnesses[-1], "reused_model_reply": reply is not None}
                if source is not None:
                    witness["source"] = str(source)
                write_json(directory / f"{request_id}-archived.json", witness)
                if reply is not None:
                    return reply
                if resume_request is not None:
                    body = resume_request(body)
            elif (protocol != "responses" or not isinstance(request_id, str)
                  or not request_id.startswith(self.invocation + "-") or request_id <= boundary):
                raise ValueError("Repeated or unexpected request after the sealed Codex prefix")
            return send(protocol, body, request_id=request_id)

        return replay

    @staticmethod
    def _rebase_workdir(item, current, replacement):
        raw = item.get('arguments', '')
        if item.get('type') != 'function_call' or 'flashrsi-codex-' not in raw:
            return item
        arguments = json.loads(raw)
        if (
            not current or not replacement or item['name'] != 'exec_command'
            or arguments.get('workdir') != current
            or raw.count(current) != 1
            or 'flashrsi-codex-' in raw.replace(current, '', 1)
        ):
            raise ValueError('Replay can only restore the archived tool working directory')
        return {**item, 'arguments': raw.replace(current, replacement, 1)}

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
    def _normalize_command_output(call, output, root):
        output = re.sub(r'\AChunk ID: [0-9a-f]+\nWall time: [0-9]+(?:\.[0-9]+)? seconds\n',
                        '<native command receipt>\n', output, count=1)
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
        skills = (r'(\(file: /tmp/cache/flashrsi/codex/)flashrsi-codex-[a-z0-9_]{8}'
                  r'(/codex/skills/\.system/[a-z0-9-]+/SKILL\.md\))')
        native_task = r'/tmp/(?:cache/flashrsi/codex/)?flashrsi-codex-[a-z0-9_]{8}/task(?=[</])'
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
        for d, root in ((actual, self.observed_task_root), (expected, archived_root)):
            d['input'] = [self._rebase_workdir(item, root, '<native task>') for item in d['input']]
            commands = {i.get('call_id'): i for i in d['input'] if i.get('type') == 'function_call'
                        and i.get('name') in ('exec_command', 'write_stdin')}
            for item in d['input']:
                if item.get('type') == 'function_call_output' and item.get('call_id') in commands:
                    item['output'] = self._normalize_command_output(commands[item['call_id']], item['output'], root)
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
