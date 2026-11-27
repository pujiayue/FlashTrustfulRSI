"""Continue a settled MiniAgent editing session at its no-tools final response."""

import base64
from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3

from trustrsi.provider import write_json


class _FinalAnswer:
    remaining = 0  # Native MiniAgent skips the tool loop and enters its finalizer.

    def __init__(self, run, name, count):
        invocation = run / "invocations" / name
        original = json.loads((invocation / "input.json").read_bytes())
        document = json.loads((invocation / "result.json").read_bytes())["document"]
        native = document["native_result"]
        ledger = run / "provider-chat/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT request, response FROM calls WHERE status='success' AND call_id=?",
                (f"{name}-{count:04d}",),
            ).fetchone()
        if not row:
            raise ValueError("Missing terminal provider receipt")
        request, response = map(json.loads, row)
        choice = response["choices"][0]
        self.messages = request["messages"]
        self.response = response
        self.original_prompt = original.get("prompt", "")
        self.files = document["edited_files"]
        if (
            not self.supports(original, native)
            or native["stop_reason"] != "llm_error: model returned no final answer text"
            or native["messages"][-1] != {"role": "assistant", "content": ""}
            or native["messages"][-2] != self.messages[-1]
            or native["usage"][-1]["call_id"] != response["id"]
            or request["tool_choice"] != "none"
            or request.get("tools")
            or choice["finish_reason"] != "stop"
            or choice["message"].get("tool_calls")
            or "<｜｜DSML｜｜" not in (choice["message"].get("content") or "")
        ):
            raise ValueError("Expected a settled, rejected text-only final answer")
        self.receipt = {
            "source": str(invocation),
            "original_calls": count,
            "original_result_sha256": sha256(
                (invocation / "result.json").read_bytes()
            ).hexdigest(),
            "terminal_request_sha256": sha256(row[0].encode()).hexdigest(),
            "terminal_response_sha256": sha256(row[1].encode()).hexdigest(),
        }

    def bind(self, invoke, out):
        write_json(out / "continued-final.json", self.receipt)

        def final_only(protocol, body, request_id=None):
            if (
                protocol != "chat"
                or body.get("tools")
                or body.get("tool_choice") != "none"
                or body["messages"] != self.messages[:2] + self.messages[-1:]
            ):
                raise ValueError("Native finalizer differs from the recorded request")
            final = self.messages[-1]["content"] + self.instruction
            return invoke(
                protocol,
                {
                    **body,
                    "messages": self.messages[:-1]
                    + [{"role": "user", "content": final}],
                },
                request_id=request_id,
            )

        return final_only



class AnalysisFinalAnswer(_FinalAnswer):
    instruction = " Return only the requested JSON object. End at its closing brace. Do not emit tool markup."

    def bind(self, invoke, out):
        from trustrsi.integrations.flashrsi.workers import encode_quoted_tool_evidence
        encoded = encode_quoted_tool_evidence(self.response, self.original_prompt)
        if encoded is self.response:
            return super().bind(invoke, out)

        def witnessed(protocol, body, request_id=None):
            if (protocol != 'chat' or body.get('tools') or body.get('tool_choice') != 'none'
                    or body['messages'] != self.messages[:2] + self.messages[-1:]):
                raise ValueError('Native finalizer differs from the sealed format-only replay')
            write_json(out/'continued-final.json', {**self.receipt, 'mode':'lossless_json_string_encoding',
                'new_model_calls':0})
            return encoded
        return witnessed

    def verify_closed(self, path):
        expected = {**self.receipt, 'mode':'lossless_json_string_encoding', 'new_model_calls':0}
        native = json.loads((path/'result.json').read_bytes())['document']['native_result']
        if (json.loads((path/'continued-final.json').read_bytes()) != expected
                or native['stop_reason'] != 'completed'
                or json.loads(native['answer']) != json.loads(self.response['choices'][0]['message']['content'])):
            raise ValueError('Witnessed native finalization differs from its settled reply')

    @staticmethod
    def supports(original, native):
        return (original["editing"] is False and original.get("edit_inputs") is None
                and original["prompt"].startswith(("[ModularRSI: analyze]", "[ModularRSI: review]"))
                and 0 < native["turns"] <= original["config"]["max_turns"])


class EditorFinalAnswer(_FinalAnswer):
    instruction = (" End after the closing design tag. Do not append or quote tool markup, "
                   "commands or a simulated tool invocation.")

    @staticmethod
    def supports(original, native):
        return original["editing"] and native["turns"] == original["config"]["max_turns"]

    def restore(self, checkout):
        from trustrsi.legacy.native_container import apply_export

        apply_export(checkout, self.files)

    def verify_export(self, document):
        # The container's new baseline is the sealed post-edit filesystem.
        # Rebase its unchanged export onto the original, pre-edit checkout.
        expected = {}
        for name, row in self.files.items():
            checksum = row.get("unchanged_sha256")
            if checksum is None:
                checksum = sha256(
                    base64.b64decode(row["data"], validate=True)
                ).hexdigest()
            expected[name] = {"mode": row["mode"], "unchanged_sha256": checksum}
        if (
            document["edited_files"] != expected
            or document["native_result"]["turns"] != 0
        ):
            raise ValueError("Finalization must preserve the sealed editor filesystem")
        document["edited_files"] = self.files


class DigestEvidenceCorrection:
    """Ask the native worker to revise its rejected digest using the original read-only evidence."""
    remaining = 0

    def __init__(self, run, name, reason):
        from .provider_receipts import settled
        match = re.fullmatch(r'RRSI digest invalid: digest evidence\[(\d+)\]\.quote must be an exact substring '
                             r'of one decoded trace value; put field names in where, not in quote', reason)
        path = run/'invocations'/name
        original = json.loads((path/'input.json').read_bytes())
        doc = json.loads((path/'result.json').read_bytes())['document']
        expected = original['edit_inputs']
        if not match or not original['prompt'].startswith('[RRSI: digest]') or set(expected or {}) != {'trace.json'}:
            raise ValueError('Expected a native digest rejection on the original trace')
        source_file=expected['trace.json']
        public_mode = 0o755 if source_file['mode'] & 0o111 else 0o644
        if not source_file['mode'] & 0o200:
            public_mode &= ~0o222
        if doc['edited_files'] != {'trace.json':{'mode':public_mode,'unchanged_sha256':source_file['sha256']}}:
            raise ValueError('Original editor altered the digest evidence')
        calls = [(q,a) for key,q,a,*_ in settled(run,'chat','https://api.deepseek.com/chat/completions')
                 if key.startswith(name+'-')]
        self.first = calls[0][0]['messages']
        terminal, response = calls[-1]
        choice = response['choices'][0]
        answer = choice['message']['content']
        if (choice['finish_reason'] != 'stop' or choice['message'].get('tool_calls')
                or answer != doc['native_result']['answer'] or doc['native_result']['stop_reason']!='completed'):
            raise ValueError('Original worker response differs from the rejected digest')
        self.history = [*terminal['messages'],{'role':'assistant','content':answer}]
        self.reason = reason
        self.witness = {'original':str(path),'original_result_sha256':sha256((path/'result.json').read_bytes()).hexdigest(),
                        'trace_sha256':expected['trace.json']['sha256'],'prior_calls':len(calls),'reason':reason}

    def bind(self, invoke, out):
        def revise(protocol, body, request_id=None):
            msgs=body['messages']
            if (protocol!='chat' or body.get('tools') or body.get('tool_choice')!='none'
                    or msgs[:-1]!=self.first or msgs[-1]['role']!='user'):
                raise ValueError('Native digest finalizer differs from the original worker')
            feedback = (self.reason+'. Revise the complete original DIGEST using only verbatim evidence visible '
                        'in your original tool results. Preserve the requested task and lens.')
            write_json(out/'continued-digest.json',self.witness)
            return invoke(protocol,{**body,'messages':[*self.history,{'role':'user','content':feedback}]},
                          request_id=request_id)
        return revise
