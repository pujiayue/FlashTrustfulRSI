"""Resume the rejected Messages reply within a partially completed Banking turn."""

from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from threading import Event
from types import SimpleNamespace

from trustrsi.evidence.claude_source import _ReplayClaudeSource, _TruncatedSourceTurn
from trustrsi.evidence.provider_receipts import settled
from trustrsi.legacy.deepseek_anthropic import MESSAGES_URL, validate_message
from trustrsi.provider import write_json

from .tau_bank_tail import _BankingEpisodeWindow
from .tau_receipts import snapshot_turn


class BankingMessagesEpisode(_BankingEpisodeWindow):
    """Restore the outer dialogue while the native binding restores the current turn."""

    retry_note = ""

    def __init__(self, run, failure, episode, rejection):
        invocation, _, ordinal = rejection["call_id"].rpartition("-")
        role, _, turn = invocation.rpartition("-")
        if ordinal != "0002":
            raise ValueError("Expected a Banking Messages stop after one settled Skill reply")
        super().__init__(run, failure, episode, 1, int(turn), rejection["call_id"],
                         role_stem=role, target_route=("messages", MESSAGES_URL))
        files, process, document = snapshot_turn(run, invocation, self.snapshot, native_messages=True)
        self.interrupted_prompt = self._prompt(files)
        self.claude_continuation = BankingMessagesTurn(run, role, invocation, process, document, rejection["call_id"])
        self.proof["replaced_request"] = rejection["call_id"]

    @property
    def verified_target_invocations(self):
        return (*super().verified_target_invocations, self.claude_continuation.archived_invocation)

    async def run(self, runtime, agent, task):
        result = await super().run(runtime, agent, task)
        if not self.claude_continuation.resumed:
            raise ValueError("Banking did not reach its corrected Messages request")
        self.proof["restored_messages"] = self.claude_continuation.restored
        return result


class BankingMessagesTurn(_ReplayClaudeSource):
    """Match the sealed Skill observation before requesting a corrected reply."""

    canonical = staticmethod(_TruncatedSourceTurn.canonical)

    def __init__(self, run, role, invocation, process, document, rejected):
        self.role, self.invocation = role, role + "-000001"
        self.archived_invocation = invocation
        ledger = run / "provider-messages" / "deepseek-debug.sqlite3"
        with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            archived = db.execute(
                "SELECT request,response,request_hash,error FROM calls WHERE call_id=? AND status='invalid_response'",
                (rejected,),
            ).fetchone()
        if archived is None:
            raise ValueError("Missing recorded Banking Messages rejection")
        raw, reply, checksum, error = archived
        boundary, rejected_reply = json.loads(raw), json.loads(reply)
        validate_message(rejected_reply)
        declared = {tool["name"] for tool in boundary["tools"]}
        bad = [block for block in rejected_reply["content"] if block["type"] == "tool_use"]
        if (process["inference_calls"] != 2 or document["status"] != "error"
                or sha256((MESSAGES_URL + "\0" + raw).encode()).hexdigest() != checksum
                or error != "ValueError: Provider returned an undeclared Messages tool: get_current_time"
                or boundary["model"] != "deepseek-flash" or rejected_reply["stop_reason"] != "tool_use"
                or "get_current_time" in declared
                or [(block["name"], block["input"]) for block in bad] != [("get_current_time", {})]):
            raise ValueError("Expected the sealed invalid Banking clock reply")
        (prior,) = (row for row in settled(run, "messages", MESSAGES_URL, witnessed_rejection=rejected)
                    if row[0].startswith(invocation + "-"))
        name, first, answer, _, _, first_digest = prior
        validate_message(answer)
        (skill,) = answer["content"]
        assistant, observation = boundary["messages"][-2:]
        if (name != invocation + "-0001" or answer["stop_reason"] != "tool_use"
                or skill["type"] != "tool_use" or skill["name"] != "Skill"
                or skill["input"] != {"skill": "flashrsi:searchqa"} or assistant["role"] != "assistant"
                or [b for b in assistant["content"] if b["type"] == "tool_use"] != [skill]
                or observation["role"] != "user" or not any(
                    b["type"] == "tool_result" and b["tool_use_id"] == skill["id"] for b in observation["content"])):
            raise ValueError("Expected the single recorded local Skill call and its result")
        self.inputs = json.loads((run / "invocations" / invocation / "input.json").read_bytes())
        self.expected = [(self.invocation + "-0001", self.canonical(first), answer, first_digest)]
        self.boundary = self.canonical(boundary)
        self.receipt = {"source": str(run), "original_skill_call": name, "original_rejection": rejected,
                        "request_sha256": checksum}
        self.restored, self.resumed, self.ready = [], False, Event()

    @property
    def tails(self):
        return {self.invocation: self}

    def take(self, output, payload):
        if output.name == self.invocation:
            config = {**payload["config"], "source_dir": self.inputs["config"]["source_dir"]}
            if {**payload, "config": config} != self.inputs:
                raise ValueError("Banking retry changed the sealed prompt, snapshot or runtime")

    def transport(self, provider, output):
        def continue_turn(protocol, body, request_id=None):
            if not self.resumed:
                if protocol != "anthropic" or self.canonical(body) != self.boundary:
                    raise ValueError("The native Banking Messages request changed at its rejected tool")
                *history, last = body["messages"]
                note = {"type": "text", "text": (
                    "The previous reply named an undeclared tool. Continue from the observed dialogue. "
                    "Use only the tools declared for this request or give a direct response."
                )}
                body = {**body, "messages": [*history, {**last, "content": [*last["content"], note]}]}
                write_json(output / "continued-banking-messages.json", {**self.receipt, "reused": self.restored})
            return provider.invoke(protocol, body, request_id=request_id)

        return super().transport(SimpleNamespace(budget=provider.budget, db=provider.db, invoke=continue_turn), output)
