from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from trustrsi.evidence.editor_tail import EditorTail, _unbilled_editor_request, reference_aliases, relocate
from trustrsi.evidence.final_answer import IntegrationFinalAnswer


class EditorTailTests(unittest.TestCase):
    def test_rrsi_evidence_alias_requires_the_same_proposal_and_both_files(self):
        original = "[RRSI: propose]\nUse rrsi-evidence-before/context.json and rrsi-evidence-before/current-diff.txt."
        current = original.replace("rrsi-evidence-before", "rrsi-evidence-after")
        self.assertEqual(reference_aliases(original, current), {"rrsi-evidence-before": "rrsi-evidence-after"})
        self.assertFalse(reference_aliases(original, current + " Change the variant."))
        self.assertFalse(reference_aliases(original, current.replace("rrsi-evidence-after/context", "rrsi-evidence-other/context")))

    def test_integration_finalizer_relocates_only_sealed_reference_paths(self):
        from hashlib import sha256

        tail = IntegrationFinalAnswer.__new__(IntegrationFinalAnswer)
        old = "modules-old/logic/checkout-old/reference.py"
        new = "modules-new/logic/checkout-new/reference.py"
        row = {"mode": 0o644, "unchanged_sha256": sha256(b"reference").hexdigest()}
        tail.files = {old: row}
        tail.aliases = {old: new}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / new
            path.parent.mkdir(parents=True)
            path.write_bytes(b"reference")
            tail.restore(root)
            self.assertEqual(path.read_bytes(), b"reference")
            self.assertFalse((root / old).exists())
            result = {"edited_files": {new: row}, "native_result": {"turns": 0}}
            tail.verify_export(result)
            self.assertEqual(result["edited_files"], {new: row})
            result["edited_files"][new] = {**row, "unchanged_sha256": "f" * 64}
            with self.assertRaisesRegex(ValueError, "preserve the sealed"):
                tail.verify_export(result)

    def test_unbilled_request_uses_only_the_witnessed_tool_transcript(self):
        name = "worker-000004"
        call = name + "-0001"
        request = {"messages": [{"role": "user", "content": "edit"}]}
        assistant = {"role": "assistant", "content": "", "tool_calls": [{"id": "actual-tool"}]}
        reply = {"role": "tool", "tool_call_id": "actual-tool", "content": "no changes"}
        result = {"native_result": {
            "messages": [*request["messages"], assistant, reply],
            "stop_reason": "llm_error: {'message': 'BudgetExceeded'}",
        }}
        choice = {"finish_reason": "tool_calls", "message": assistant}
        with patch("trustrsi.evidence.provider_receipts.settled", return_value=[(call,)]):
            rebuilt = _unbilled_editor_request(None, name, result, [(call,)], request, choice)
            self.assertEqual(rebuilt["messages"], result["native_result"]["messages"])
            result["native_result"]["messages"][-1] = {**reply, "tool_call_id": "different-tool"}
            with self.assertRaisesRegex(ValueError, "does not witness an unbilled request"):
                _unbilled_editor_request(None, name, result, [(call,)], request, choice)

    def test_only_native_reference_names_are_relocated(self):
        core = "same evidence\nModule reference directories (do not edit): "
        a = '{"logic":"modules-a/logic/checkout-x"}'
        b = '{"logic":"modules-b/logic/checkout-y"}'
        aliases = reference_aliases(core + a, core + b)
        self.assertEqual(
            relocate("modules-a/logic/checkout-x/file", aliases),
            "modules-b/logic/checkout-y/file",
        )
        self.assertFalse(reference_aliases(core + a, "other" + core + b))
        with self.assertRaisesRegex(ValueError, "Unexpected native"):
            reference_aliases(core + a, core + '{"logic":"../../escape"}')

    def test_editor_rebases_the_partially_applied_file_and_preserves_further_edits(self):
        from hashlib import sha256
        from base64 import b64encode
        tail = EditorTail.__new__(EditorTail)
        key = 'agent.py'
        partial = b'first edit'
        checksum = sha256(partial).hexdigest()
        tail.edits = {key:checksum}
        tail.files = {key:{'mode':0o644,'data':b64encode(partial).decode()}}
        tail.aliases = {}
        tail.history_hashes = {}
        tail.normalized_history = ()
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp)/key
            file.write_bytes(b'original')
            tail.restore(Path(temp))
            self.assertEqual(file.read_bytes(),partial)
        doc = {'edited_files':{key:{'mode':0o644,'unchanged_sha256':checksum}}}
        tail.verify_export(doc)
        self.assertEqual(doc['edited_files'],tail.files)
        more={'edited_files':{key:{'mode':0o644,'data':b64encode(b'additional edit').decode()}}}
        tail.verify_export(more)
        self.assertNotEqual(more['edited_files'],tail.files)
        with self.assertRaisesRegex(ValueError,'checkpoint'):
            tail.verify_export({'edited_files':{key:{'mode':0o644,'unchanged_sha256':'f'*64}}})

    def test_relocated_history_requires_the_verified_checksum_after_continuation(self):
        tail = EditorTail.__new__(EditorTail)
        old = "history-old/index.json"
        new = "history-new/index.json"
        tail.aliases = {"history-old": "history-new"}
        tail.normalized_history = (old,)
        tail.history_hashes = {new: ("original", "relocated")}
        tail.files = {old: {"unchanged_sha256": "original", "mode": 0o644}}
        tail.edits = {}
        entry = {"unchanged_sha256": "relocated", "mode": 0o644}
        tail.verify_export({"edited_files": {new: entry}})
        for invalid in ({"unchanged_sha256": "original", "mode": 0o644}, {**entry, "mode": 0o664}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "changed native history"):
                tail.verify_export({"edited_files": {new: invalid}})

    def test_real_transcript_is_restored_once_per_request_with_tools_bound(self):
        tail = EditorTail.__new__(EditorTail)
        base = [{"role": "user", "content": "question"}]
        old = base + [{"role": "assistant", "content": "first result"}]
        tool = {"type": "function", "function": {"name": "write_file"}}
        tail.first = {"messages": base}
        tail.request = {"messages": old, "tools": [tool]}
        tail.native_tools = [tool]
        tail.withheld_tools = ()
        tail.receipt = {"prior_successful_calls": 1}
        tail.aliases = {}
        tail.truncated = False
        with tempfile.TemporaryDirectory() as temp:
            provider = Mock(return_value={})
            send = tail.bind(provider, Path(temp))
            send("chat", {"messages": base, "tools": [tool]}, request_id="new-1")
            delivered = provider.call_args.args[1]["messages"]
            self.assertEqual(delivered[:2], old)
            self.assertEqual(len(delivered), 3)
            with self.assertRaisesRegex(ValueError, "tools changed"):
                send("chat", {"messages": base, "tools": [{"name": "other"}]})
            with self.assertRaisesRegex(ValueError, "prompt differs"):
                send("chat", {"messages": [{"role": "user", "content": "wrong"}]})
            self.assertEqual(provider.call_count, 1)
            tail.truncated = True
            send = tail.bind(provider, Path(temp))
            send("chat", {"messages": base, "tools": [tool]}, request_id="new-2")
            delivered = provider.call_args.args[1]["messages"]
            self.assertEqual(delivered[:2], old)
            self.assertIn("planned action has not run", delivered[-1]["content"])
            shell = {"type": "function", "function": {"name": "shell"}}
            tail.native_tools = [tool, shell]
            tail.long_write = True
            tail.withhold_full_file_writes()
            send = tail.bind(provider, Path(temp))
            source_request = {"messages": base, "tools": [tool, shell]}
            send("chat", source_request, request_id="new-3")
            self.assertEqual(provider.call_args.args[1]["tools"], [shell])
            self.assertEqual(source_request["tools"], [tool, shell])
