import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from trustrsi.evidence.first_source_call import FirstSourceCall, checkout_request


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

    def test_wrong_or_duplicate_first_turn_never_reaches_provider(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            old, dest = root / "old", root / "new"
            out = dest / "invocations" / "source-000001"
            out.mkdir(parents=True)
            first = FirstSourceCall.__new__(FirstSourceCall)
            first.harness = "opencode"
            first.source, first.used = old, False
            first.request, first.response = body("11111111", "q"), {"id": "original"}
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
                invoke("chat", body("22222222", "other"), first.call)
            self.assertFalse(first.used)
            self.assertEqual(
                invoke("chat", body("22222222", "q"), first.call), first.response
            )
            with self.assertRaises(ValueError):
                invoke("chat", body("22222222", "q"), first.call)
            self.assertEqual(invoke("chat", {}, "source-000001-0002"), {"id": "next"})
            first.harness, first.used = "openclaw", False
            with self.assertRaises(ValueError):
                invoke("chat", body("22222222", "q"), first.call)
            self.assertEqual(invoke("chat", first.request, first.call), first.response)
