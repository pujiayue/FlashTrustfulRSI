"""Continue a settled MiniAgent editing session at its no-tools final response."""

import base64
from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3

from trustrsi.provider import write_json


class SourceBudgetTail:
    """Restore settled source turns before the first unbilled request."""

    def __init__(self, run, invocation, count, *, environment=None, live_invocation=None):
        from .editor_tail import _unbilled_native_request
        from .provider_receipts import settled

        original = json.loads((invocation / "input.json").read_bytes())
        document = json.loads((invocation / "result.json").read_bytes())["document"]
        replies = [(name, request, reply, checksum) for name, request, reply, _, _, checksum in
                   settled(run, "chat", "https://api.deepseek.com/chat/completions")
                   if name.startswith(invocation.name + "-")]
        if (not replies or len(replies) != count or original["editing"] or original.get("environment") != environment
                or [r[0] for r in replies] != [f"{invocation.name}-{i:04d}" for i in range(1, count + 1)]
                or document["native_result"]["turns"] != count + 1):
            raise ValueError("Expected a stateless terminal MiniAgent source budget stop")
        _, request, response, _ = replies[-1]
        choice, = response["choices"]
        self.request = _unbilled_native_request(document, request, choice)
        self.remaining = original["config"]["max_turns"]
        self.live_invocation = live_invocation or invocation.name
        self.replies = replies
        self.index = 0
        self.resumed = False

    @staticmethod
    def matches_request(current, archived):
        return current == archived

    def bind(self, invoke, out):
        def transport(protocol, body, request_id=None):
            if self.resumed:
                return invoke(protocol, body, request_id=request_id)
            current = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.index < len(self.replies):
                _, expected, reply, _ = self.replies[self.index]
                live_id = f"{self.live_invocation}-{self.index + 1:04d}"
                if protocol != "chat" or request_id != live_id or not self.matches_request(current, expected):
                    raise ValueError("Native source call differs from its sealed replay")
                self.index += 1
                return reply
            live_id = f"{self.live_invocation}-{len(self.replies) + 1:04d}"
            if protocol != "chat" or request_id != live_id or not self.matches_request(current, self.request):
                raise ValueError("Native source continuation changed the unbilled request")
            self.resumed = True
            write_json(out / "continued-source-budget.json", self.witness(request_id))
            return invoke(protocol, body, request_id=request_id)

        return transport

    def witness(self, request_id):
        return {"resumed_call": request_id, "replayed_provider_requests": {row[0]: row[3] for row in self.replies},
                "additional_calls_in_replay": 0}

    def verify_closed(self, run, invocation, count):
        from .provider_receipts import settled

        entries = [row for row in settled(run, "chat", "https://api.deepseek.com/chat/completions")
                   if row[0].startswith(invocation.name + "-")]
        first = len(self.replies) + 1
        resume_id = f"{invocation.name}-{first:04d}"
        result = json.loads((invocation / "result.json").read_bytes())["document"]["native_result"]
        process = json.loads((invocation / "process.json").read_bytes())
        if (not entries or count != len(entries) or process["returncode"] or process.get("wire_errors")
                or process["inference_calls"] != first - 1 + count
                or [row[0] for row in entries] != [f"{invocation.name}-{i:04d}" for i in range(first, first + count)]
                or not self.matches_request(entries[0][1], self.request) or result["stop_reason"] != "completed"
                or json.loads((invocation / "continued-source-budget.json").read_bytes()) != self.witness(resume_id)):
            raise ValueError("Finished source task differs from its sealed budget continuation")
        final, = entries[-1][2]["choices"]
        if (final["finish_reason"] != "stop" or final["message"].get("tool_calls")
                or final["message"]["content"] != result["answer"]):
            raise ValueError("Finished source answer differs from its official terminal reply")

    def verify_export(self, document):
        if not self.resumed or document["native_result"]["stop_reason"] != "completed":
            raise ValueError("The continued native source task did not complete")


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
        self.aliases = {}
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
        from .editor_tail import relocate

        messages = [
            {**message, "content": relocate(message["content"], self.aliases)}
            if "content" in message else message
            for message in self.messages
        ]
        write_json(out / "continued-final.json", self.receipt)

        def final_only(protocol, body, request_id=None):
            if (
                protocol != "chat"
                or body.get("tools")
                or body.get("tool_choice") != "none"
                or body["messages"] != messages[:2] + messages[-1:]
            ):
                raise ValueError("Native finalizer differs from the recorded request")
            final = messages[-1]["content"] + self.instruction
            return invoke(
                protocol,
                {
                    **body,
                    "messages": messages[:-1]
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

        apply_export(checkout, self._checkout_files())

    def _checkout_files(self):
        from .editor_tail import relocate

        return {relocate(name, self.aliases): row for name, row in self.files.items()}

    def verify_export(self, document):
        # The container's new baseline is the sealed post-edit filesystem.
        # Rebase its unchanged export onto the original, pre-edit checkout.
        expected = {}
        files = self._checkout_files()
        for name, row in files.items():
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
        document["edited_files"] = files


class IntegrationFinalAnswer(EditorFinalAnswer):
    """Keep the sealed integration checkout and request only its missing final text."""

    instruction = " Briefly describe the already-applied integration edits. Return plain text without tool markup or simulated tool calls."

    @staticmethod
    def supports(original, native):
        return original["prompt"].startswith("[ModularRSI: integrate]") and EditorFinalAnswer.supports(original, native)


class DigestEvidenceCorrection:
    """Ask the native worker to revise its rejected digest using the original read-only evidence."""
    remaining = 0
    verified_feedback = ""
    SHORT_QUOTE_GUIDANCE = (
        " Keep one to three short quotes. Copy a single decoded string value verbatim in each quote, "
        "using where for its location. Omit claims that do not have a literal supporting quote."
    )

    def __init__(self, run, name, reason):
        from .provider_receipts import settled
        match = re.fullmatch(r'RRSI digest invalid: digest evidence\[(\d+)\]\.quote must be an exact substring '
                             r'of one decoded trace value; put field names in where, not in quote', reason)
        too_long = reason == 'RRSI digest invalid: digest exceeds 6000 characters'
        path = run/'invocations'/name
        original = json.loads((path/'input.json').read_bytes())
        doc = json.loads((path/'result.json').read_bytes())['document']
        expected = original['edit_inputs']
        if not (match or too_long) or not original['prompt'].startswith('[RRSI: digest]') or set(expected or {}) != {'trace.json'}:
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
        if too_long:
            from trustrsi.integrations.flashrsi.workers import verify_rrsi_digest_length_rejection

            verify_rrsi_digest_length_rejection(answer)
            self.verified_feedback = (
                ' Keep the digest under 5000 characters. Use at most five short decisive excerpts and concise notes.'
            )
        self.history = [*terminal['messages'],{'role':'assistant','content':answer}]
        self.reason = reason
        self.witness = {'original':str(path),'original_result_sha256':sha256((path/'result.json').read_bytes()).hexdigest(),
                        'trace_sha256':expected['trace.json']['sha256'],'prior_calls':len(calls),'reason':reason}

    def _feedback(self):
        return (self.reason + '. Revise the complete original DIGEST using only verbatim evidence visible '
                'in your original tool results. Preserve the requested task and lens.' + self.verified_feedback)

    def attach_rejected_revision(self, request, response, reason, receipt):
        choices = response["choices"]
        expected = [*self.history, {"role": "user", "content": self._feedback()}]
        if (request["messages"] != expected or request.get("tools") or request.get("tool_choice") != "none"
                or len(choices) != 1 or choices[0]["finish_reason"] != "stop"
                or choices[0]["message"].get("tool_calls")
                or not isinstance(choices[0]["message"].get("content"), str)
                or not re.fullmatch(r"RRSI digest invalid: digest evidence\[\d+\]\.quote must be an exact substring "
                                    r"of one decoded trace value; put field names in where, not in quote", reason)):
            raise ValueError("The second digest revision differs from its archived evidence")
        self.history = [*expected, {"role": "assistant", "content": choices[0]["message"]["content"]}]
        self.reason = reason
        self.verified_feedback = self.SHORT_QUOTE_GUIDANCE
        self.witness["first_revision"] = receipt

    def bind(self, invoke, out):
        def revise(protocol, body, request_id=None):
            msgs=body['messages']
            if (protocol!='chat' or body.get('tools') or body.get('tool_choice')!='none'
                    or msgs[:-1]!=self.first or msgs[-1]['role']!='user'):
                raise ValueError('Native digest finalizer differs from the original worker')
            feedback = self._feedback()
            write_json(out/'continued-digest.json',self.witness)
            return invoke(protocol,{**body,'messages':[*self.history,{'role':'user','content':feedback}]},
                          request_id=request_id)
        return revise


class ModularAnalysisRevision:
    """Ask for a single stateless revision of a specific sealed analysis result."""

    remaining = 0

    def __init__(self, run, name, reason):
        from .invocation_prefix import signature
        from .provider_receipts import settled

        path = run / "invocations" / name
        original, process, saved = (json.loads((path / key).read_bytes())
                                    for key in ("input.json", "process.json", "result.json"))
        native = saved["document"]["native_result"]
        rows = [row for row in settled(run, "chat", "https://api.deepseek.com/chat/completions")
                if row[0].startswith(name + "-")]
        if not rows:
            raise ValueError("Missing the official ModularRSI analysis response")
        terminal, request, response, _, _, request_hash = rows[-1]
        (choice,) = response["choices"]
        answer = choice["message"]["content"]
        if (original["editing"] or not original["prompt"].startswith("[ModularRSI: analyze]\n")
                or signature(original) != saved["input_sha256"]
                or process["returncode"] or process["inference_calls"] != len(rows)
                or [row[0] for row in rows] != [f"{name}-{i:04d}" for i in range(1, len(rows)+1)]
                or native["stop_reason"] != "completed" or native["answer"] != answer
                or choice["finish_reason"] != "stop" or choice["message"].get("tool_calls")):
            raise ValueError("Expected the sealed stateless ModularRSI analysis reply")
        feedback, reason_witness = self.revision(answer, original["prompt"], reason)
        self.first = rows[0][1]["messages"]
        if request["messages"][:len(self.first)] != self.first:
            raise ValueError("The terminal analysis changed its original task context")
        self.context = [*request["messages"], {"role": "assistant", "content": answer},
                        {"role": "user", "content": feedback}]
        self.receipt = {"original_request": terminal, "request_sha256": request_hash,
                        "original_result_sha256": sha256((path / "result.json").read_bytes()).hexdigest(),
                        "prior_official_calls": len(rows), **reason_witness}

    def bind(self, invoke, output):
        def revise(protocol, body, request_id=None):
            messages = body["messages"]
            if (protocol != "chat" or body.get("tools") or body.get("tool_choice") != "none"
                    or messages[:-1] != self.first or messages[-1]["role"] != "user"):
                raise ValueError("The analysis retry differs from the original worker input")
            write_json(output / "continued-modular-finding.json", self.receipt)
            return invoke(protocol, {**body, "messages": self.context}, request_id=request_id)

        return revise


class ModularFindingFinalAnswer(ModularAnalysisRevision):
    """Request the missing change field using the already observed analysis context."""

    @staticmethod
    def revision(answer, prompt, reason):
        (finding,) = json.loads(answer)
        if not isinstance(finding, dict):
            raise ValueError("Expected one sealed native finding object")
        fields = dict(line.split(": ", 1) for line in prompt.splitlines()[1:4])
        targets = json.loads(fields["Editable module files"])
        tasks = {row["task_id"] for row in json.loads(fields["Contrastive task evidence"])}
        cited = finding.get("task_ids")
        if (reason != "finding must cite an editable file and supplied tasks"
                or set(finding) != {"target", "task_ids", "rationale"} or finding["target"] not in targets
                or not isinstance(cited, list) or not cited or not set(cited) <= tasks
                or not isinstance(finding["rationale"], str) or not finding["rationale"].strip()):
            raise ValueError("Expected an otherwise valid analysis missing only the change field")
        return (
            "Your previous finding lacked the required change field. Return one JSON array. "
            "Each finding must contain target, task_ids, rationale, and change. Use only supplied files "
            "and task IDs. Return [] if the available evidence does not support an actionable change.",
            {"missing_field": "change"},
        )
