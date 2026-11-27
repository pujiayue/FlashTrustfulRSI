"""Historical output can be used once and only for the same effective native request."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json


class InvocationPrefixTests(unittest.TestCase):
    def test_replay_binds_request_provenance_and_preserves_output(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = root / "old"
            target = root / "new"
            name = "worker-000001"
            old = source / "invocations" / name
            new = target / "invocations" / name
            request = {
                "prompt": "[ModularRSI: analyze]",
                "snapshot_id": "original",
                "config": {"source_dir": str(source / "worker-seed")},
            }
            document = {"native_result": {"stop_reason": "completed", "answer": "[]"}}
            write_json(old / "input.json", request)
            write_json(
                old / "result.json",
                {"input_sha256": signature(request), "document": document},
            )
            write_json(old / "process.json", {"returncode": 0, "inference_calls": 1})
            recipe = {
                "model": "deepseek-flash",
                "algorithm": {"name": "modular_rsi"},
                "harness": "pi",
            }
            write_json(
                source / "manifest.json",
                {
                    **recipe,
                    "upstream_commit": "code",
                    "image": "image",
                    "runs_formal_eval": False,
                },
            )
            write_json(source / "status.json", {"status": "failed"})
            binding = {
                "directory": str(source),
                "manifest_sha256": digest(source / "manifest.json"),
            }
            ledger = {
                "model": "deepseek-flash",
                "endpoint": "https://api.deepseek.com/chat/completions",
                "accounted_input": 20, "accounted_output": 3,
                "calls": [{"state": "success", "call_id": name + "-1"}],
            }
            with (patch("trustrsi.deepseek_debug.ledger_status", return_value=ledger),
                  patch("trustrsi.evidence.invocation_prefix.settled_spend", return_value=99) as spent):
                prefix = InvocationPrefix(binding, recipe, "image", "code")
            spent.assert_called_once_with(source,1)
            self.assertEqual(prefix.usage,{'requests':1,'input_tokens':20,'output_tokens':3})
            self.assertEqual(prefix.spent,99)
            relocated = {
                **request,
                "config": {"source_dir": str(target / "worker-seed")},
            }
            with self.assertRaisesRegex(ValueError, "inputs differ"):
                prefix.take(new, {**relocated, "prompt": "different"})
            with self.assertRaisesRegex(ValueError, "before the prefix ended"):
                prefix.take(new.with_name("worker-000002"), relocated)
            self.assertEqual(prefix.take(new, relocated), document)
            self.assertEqual(
                json.loads((new / "reused.json").read_bytes())["new_model_calls"], 0
            )
            with self.assertRaisesRegex(ValueError, "Repeated"):
                prefix.take(new, relocated)
            self.assertIsNone(prefix.take(new.with_name("worker-000002"), relocated))
            write_json(source / "trust/events.json", [{"sequence": 1, "kind": "start"}])
            write_json(target / "trust/events.json", [{"sequence": 1, "kind": "other"}])
            with self.assertRaisesRegex(ValueError, "Native history diverged"):
                prefix.verify_history(target / "trust")
            write_json(
                target / "trust/events.json",
                [{"sequence": 1, "kind": "start"}, {"sequence": 2, "kind": "end"}],
            )
            prefix.verify_history(target / "trust")
            self.assertEqual(
                json.loads((target / "trust/continued-prefix.json").read_bytes())[
                    "reused_invocations"
                ],
                1,
            )
