import json
import unittest
from unittest.mock import Mock, patch
from trustrsi.evidence.worker_path import SkillPathFeedback


class SkillPathTests(unittest.TestCase):
    def test_only_the_rejected_merge_is_sent_back_to_the_provider(self):
        def item(index, prompt, response):
            body = {"messages": [{"role": "user", "content": prompt}]}
            key = f"text-worker-{index:08d}"
            raw = {"choices": [{"message": {"content": json.dumps(response)}}]}
            return (
                key,
                {"stream": False, "thinking": {"type": "disabled"}, **body},
                raw,
            ), body

        first, first_body = item(1, "[SkillOpt: failure]", {"edits": []})
        merge, merge_body = item(
            2, "[SkillOpt: merge]", {"edits": [{"path": "skills/wrong.md"}]}
        )
        with patch(
            "trustrsi.evidence.worker_path.settled", return_value=[first, merge]
        ):
            feedback = SkillPathFeedback(
                "unused",
                "path must match exactly one component: skills/wrong.md",
                (".pi/agent/skills/**",),
            )
        provider = Mock()
        send = feedback.transport(provider).invoke
        with self.assertRaisesRegex(ValueError, "differs"):
            send("chat", merge_body, request_id=merge[0])
        self.assertEqual(send("chat", first_body, request_id=first[0]), first[2])
        provider.invoke.assert_not_called()
        send("chat", merge_body, request_id=merge[0])
        self.assertEqual(provider.invoke.call_count, 1)
        messages = provider.invoke.call_args.args[1]["messages"]
        self.assertEqual(
            messages[-2]["content"], merge[2]["choices"][0]["message"]["content"]
        )
        self.assertIn(".pi/agent/skills/**", messages[-1]["content"])
