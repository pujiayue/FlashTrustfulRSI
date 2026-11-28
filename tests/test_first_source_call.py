import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from trustrsi.evidence.first_source_call import FirstSourceCall, checkout_request, hermes_request


def body(checkout, task):
    system = "\n".join(
        f"Instructions from: /tmp/checkout-{checkout}/{name}.md"
        for name in ("AGENTS", "SOUL")
    )
    return {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": task},
        ],
        "model": "deepseek-flash",
        "thinking": {"type": "disabled"},
        "stream": False,
    }


class FirstSourceTests(unittest.TestCase):
    def test_only_resource_headers_may_change(self):
        self.assertEqual(
            checkout_request(body("11111111", "q")),
            checkout_request(body("22222222", "q")),
        )
        self.assertNotEqual(
            checkout_request(body("11111111", "q")),
            checkout_request(body("11111111", "new")),
        )
        modified = body("11111111", "q")
        modified["messages"][0]["content"] += (
            "\nInstructions from: /tmp/checkout-12345678/SOUL.md"
        )
        with self.assertRaises(ValueError):
            checkout_request(modified)

    def test_hermes_only_normalizes_three_native_headers(self):
        def req(tag, task='math'):
            return {"messages":[{"role":"system","content":
                f"Active Hermes profile: default. Other profiles (if any) live under /tmp/checkout-{tag}/profiles/<name>/.\n"
                f"Current working directory: /tmp/flashrsi-hermes-{tag}/work\n"
                f"Scratch directory: /tmp/flashrsi-hermes-shell-{tag}/scratch (TMPDIR points here)"
            },{"role":"user","content":task}]}
        self.assertEqual(hermes_request(req('11111111')), hermes_request(req('22222222')))
        self.assertNotEqual(hermes_request(req('11111111')), hermes_request(req('11111111','changed')))
        with self.assertRaises(ValueError):
            hermes_request(req('unsafe'))

    def test_wrong_or_duplicate_first_turn_never_reaches_provider(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            old, dest = root / "old", root / "new"
            out = dest / "invocations" / "source-000001"
            out.mkdir(parents=True)
            first = FirstSourceCall.__new__(FirstSourceCall)
            first.harness = "opencode"
            first.source, first.position = old, 0
            request, response = body("11111111", "q"), {"id":"original"}
            call = "source-000001-0001"
            first.replies = [(call, request, response, {})]
            first.seal = {"process_cpu_seconds": 12}
            first.input = {"config": {"source_dir": str(old / "seed")}}
            invoke = first.bind(
                out,
                {
                    "config": {
                        "source_dir": str(dest / "seed"),
                        "_trust_process_cpu_seconds": 12,
                    }
                },
                lambda *a, **kw: {"id": "next"},
            )
            with self.assertRaises(ValueError):
                invoke("chat", body("22222222", "other"), call)
            self.assertFalse(first.used)
            self.assertEqual(
                invoke("chat", body("22222222", "q"), call), response
            )
            with self.assertRaises(ValueError):
                invoke("chat", body("22222222", "q"), call)
            self.assertEqual(invoke("chat", {}, "source-000001-0002"), {"id": "next"})
            first.harness, first.position = "openclaw", 0
            with self.assertRaises(ValueError):
                invoke("chat", body("22222222", "q"), call)
            first.replies.append(("source-000001-0002", body("11111111","tool result"), {"id":"original2"}, {}))
            self.assertEqual(invoke("chat", request, call), response)
            with self.assertRaises(ValueError):
                invoke("chat", body("11111111","changed tool result"), "source-000001-0002")
            self.assertFalse(first.used)
            self.assertEqual(invoke("chat", body("11111111","tool result"), "source-000001-0002"), {"id":"original2"})
            self.assertTrue(first.used)
            from trustrsi.deepseek_debug import DebugBudget
            first.input_tokens, first.output_tokens = 100, 12
            first.request_count = len(first.replies)
            budget = first.remaining_budget(DebugBudget())
            self.assertEqual((budget.requests, budget.input_tokens, budget.output_tokens), (2, 63900, 1012))
