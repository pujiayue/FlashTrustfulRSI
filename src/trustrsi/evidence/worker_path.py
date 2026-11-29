"""Resume a native SkillOpt consolidation after an observed out-of-scope path."""

import json
from types import SimpleNamespace

from .provider_receipts import settled


class SkillPathFeedback:
    def __init__(self, source, message, rules, *, allow_single_reflection=False):
        if (
            not message.startswith("path must match exactly one component: ")
            or not rules
        ):
            raise ValueError("Expected an original native path rejection")
        self.instruction = (
            f"The original candidate was rejected: {message}. "
            f"The native skill component permits these path patterns: {list(rules)}. "
            "Return a new patch in the original schema using permitted paths."
        )
        self.replies = {}
        self.rejected = None
        self.corrected = False
        calls = settled(source, "chat", "https://api.deepseek.com/chat/completions")
        for name, request, answer, *_ in calls:
            if not name.startswith("text-worker-"):
                continue
            prompt = request["messages"][-1]["content"]
            if self.rejected is None:
                if prompt.startswith("[SkillOpt: merge]"):
                    self.rejected = name, request, answer
                else:
                    self.replies[name] = request, answer
        if self.rejected is None and allow_single_reflection and len(self.replies) == 1:
            name, (request, answer) = next(iter(self.replies.items()))
            prompt = request["messages"][-1]["content"]
            if prompt.startswith("[SkillOpt: success]\n"):
                self.rejected = name, request, answer
                del self.replies[name]
        if self.rejected is None:
            raise ValueError("Missing original SkillOpt candidate request")
        patch = json.loads(self.rejected[2]["choices"][0]["message"]["content"])
        path = message.removeprefix("path must match exactly one component: ")
        if path not in [edit["path"] for edit in patch["edits"]]:
            raise ValueError("Recorded candidate did not propose the rejected path")

    def transport(self, provider):
        def invoke(protocol, body, request_id=None):
            if self.corrected or not (request_id or "").startswith("text-worker-"):
                return provider.invoke(protocol, body, request_id=request_id)
            original = {"stream": False, "thinking": {"type": "disabled"}, **body}
            if self.replies:
                name = next(iter(self.replies))
                request, answer = self.replies[name]
                if protocol != "chat" or name != request_id or original != request:
                    raise ValueError(
                        "SkillOpt reflection differs from its original receipt"
                    )
                del self.replies[name]
                return answer
            name, request, answer = self.rejected
            if protocol != "chat" or name != request_id or original != request:
                raise ValueError(
                    "SkillOpt candidate request differs from its original receipt"
                )
            previous = answer["choices"][0]["message"]["content"]
            corrected = {
                **body,
                "messages": [
                    *body["messages"],
                    {"role": "assistant", "content": previous},
                    {"role": "user", "content": self.instruction},
                ],
            }
            response = provider.invoke(protocol, corrected, request_id=request_id)
            self.corrected = True
            return response

        return SimpleNamespace(budget=provider.budget, invoke=invoke)
