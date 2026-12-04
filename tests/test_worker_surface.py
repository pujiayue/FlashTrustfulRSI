import asyncio
from dataclasses import dataclass
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from trustrsi.integrations.flashrsi.workers import (
    unique_json_suffix, bind_modular_json_suffix, modular_json_envelope, identical_json_repeat,
)


class WorkerSurfaceTests(unittest.TestCase):
    def test_banking_analysis_revision_requires_one_grounded_incomplete_finding(self):
        from trustrsi.integrations.flashrsi.tau_bank_source import _PrefacedBankingFinding

        prompt = ('[ModularRSI: analyze]\nEditable module files: ["guide.py"]\n'
                  'Contrastive task evidence: [{"task_id":"dev-1"}]\nSchema: native')
        reason = "finding must cite an editable file and supplied tasks"
        finding = {"target": "guide.py", "task_ids": ["dev-1"], "rationale": "Observed missed step"}
        original = "One candidate finding follows.\n" + json.dumps([finding])
        feedback, witness = _PrefacedBankingFinding.revision(original, prompt, reason)
        self.assertIn("change field", feedback)
        self.assertEqual(witness, {"missing_field": "change"})
        for bad in (
            original + "\n[]",
            original.replace("dev-1", "out-of-split"),
            original.replace("guide.py", "outside.py"),
            "Finding.\n" + json.dumps([{**finding, "change": "Already complete"}]),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _PrefacedBankingFinding.revision(bad, prompt, reason)

    def test_missing_list_opening_preserves_one_sealed_finding(self):
        from trustrsi.evidence.worker_reply import _missing_list_opening

        finding = {"target": "task_completion_detection", "task_ids": ["dev-1"],
                   "rationale": 'Keep the observed value "]".', "change": "Return a final answer."}
        raw = json.dumps(finding) + "]"
        with self.assertRaises(json.JSONDecodeError) as caught:
            json.loads(raw)
        rejection = str(caught.exception)
        self.assertEqual(_missing_list_opening(raw, rejection), "[" + raw)
        self.assertEqual(json.loads(_missing_list_opening(raw, rejection)), [finding])
        with self.assertRaisesRegex(ValueError, "closing list bracket"):
            _missing_list_opening(raw + "[]", rejection)
        with self.assertRaisesRegex(ValueError, "rejection"):
            _missing_list_opening(raw, "different error")

    def test_sealed_analysis_envelope_uses_only_the_original_json(self):
        from trustrsi.evidence.worker_reply import _analysis_envelope

        error = "Extra data: line 3 column 1 (char 4)"
        self.assertEqual(_analysis_envelope("[]\n\n没有可采纳的改动。", error), "[]")
        with self.assertRaisesRegex(ValueError, "unambiguous"):
            _analysis_envelope("[]\n\n另一个建议是 [1]", error)
        with self.assertRaisesRegex(ValueError, "rejection"):
            _analysis_envelope("[]\n\n没有可采纳的改动。", "Invalid worker output")

    @unittest.skipUnless(find_spec("flashrsi"), "optional native FlashRSI")
    def test_sealed_digest_changes_only_framing_and_requires_exact_trace_quotes(self):
        from trustrsi.evidence.worker_reply import _rrsi_digest

        trace = json.dumps({"task_id": "task", "answer": "original phrase"})
        checksum = sha256(trace.encode()).hexdigest()
        request = {"prompt": "[RRSI: digest]\nTask: task; lens: failure; follow-up questions: []",
                   "edit_inputs": {"trace.json": {"sha256": checksum}}}
        document = {"edited_files": {"trace.json": {"unchanged_sha256": checksum}}}
        body = {"messages": [{"role": "tool", "content": trace}]}
        digest = '{"task_id":"task","lens":"failure","evidence":[{"quote":"original phrase"}]}'
        trailer = "</｜｜DSML｜｜ parameter>\n</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>"
        original = "<DIGEST>" + digest + trailer
        rejection = "RRSI digest invalid: Expecting value: line 1 column 1 (char 0)"
        self.assertEqual(_rrsi_digest(original, rejection, request, document, body), f"<DIGEST>{digest}</DIGEST>")
        with self.assertRaisesRegex(ValueError, "exact quote"):
            _rrsi_digest(original.replace("original phrase", "invented phrase"), rejection, request, document, body)
        with self.assertRaisesRegex(ValueError, "same trace bytes"):
            _rrsi_digest(original, rejection, request, document, {"messages": []})
        with self.assertRaisesRegex(ValueError, "trailing material"):
            _rrsi_digest(original + "extra", rejection, request, document, body)

    @unittest.skipUnless(find_spec("flashrsi"), "optional native FlashRSI")
    def test_claude_cached_source_keeps_snapshot_validation_and_opens_no_provider(self):
        from trustrsi.legacy.claude_container import bind_claude_code

        config = {"llm": {"model_name": "deepseek-flash", "api_key": "no-secret", "base_url": "http://model-gateway"}}
        actor = NS(config=config, snapshot=NS(id="snapshot", files={"CLAUDE.md": NS(content=b"old")}))
        prefix = NS(take=Mock(return_value={"status": "finished", "output": "archived",
            "usage": {"ftrsi_materialized_files": {"CLAUDE.md": sha256(b"old").hexdigest()}}}))
        with tempfile.TemporaryDirectory() as tmp, patch("trustrsi.legacy.claude_container.AnthropicSocket") as socket:
            root = Path(tmp)
            bind_claude_code(actor, image="local", provider=NS(), artifact_dir=root / "invocations",
                             upstream=root / "unused", role="source", prefix=prefix)
            self.assertEqual(asyncio.run(actor._run("frozen question")).output, "archived")
            self.assertEqual(prefix.take.call_args.args, (
                root / "invocations/source-000001",
                {"prompt": "frozen question", "snapshot_id": "snapshot", "config": config, "editing": False},
            ))
            actor.snapshot.files["CLAUDE.md"].content = b"different"
            with self.assertRaisesRegex(ValueError, "materialize"):
                asyncio.run(actor._run("frozen question"))
            socket.assert_not_called()

    def test_sealed_review_removes_only_the_witnessed_assessment(self):
        from trustrsi.evidence.worker_reply import _review_assessment

        rejection = "ModularRSI review requires boolean accept and non-empty reason"
        reply = {"accept": True, "reason": 'Reviewed "scope"\nexactly.',
                 "assessment": "consistent with requested scope"}
        self.assertEqual(
            json.loads(_review_assessment(json.dumps(reply), rejection)),
            {"accept": True, "reason": reply["reason"]},
        )
        for unexpected in (
            json.dumps({**reply, "accept": False}),
            json.dumps({**reply, "assessment": "must reject"}),
            json.dumps(reply)[:-1] + ', "accept": false}',
            json.dumps({**reply, "reason": ""}),
        ):
            with self.subTest(unexpected=unexpected), self.assertRaises(ValueError):
                _review_assessment(unexpected, rejection)

    def test_repeated_json_must_have_the_same_values_and_native_fields(self):
        fence = chr(96) * 3
        duplicate = '[]\n' + fence + 'json\n[]\n' + fence
        self.assertEqual(identical_json_repeat(duplicate, list), '[]')
        different = duplicate.replace('json\n[]', 'json\n[{}]')
        bad_schema = duplicate.replace('[]', '[{}]')
        for rejected in (different, bad_schema, duplicate + '\nextra commentary'):
            self.assertEqual(identical_json_repeat(rejected, list), rejected)

    def test_authoritative_leading_json_rejects_ambiguous_followup(self):
        self.assertEqual(modular_json_envelope('[]\n\nNo supported findings.', list), '[]')
        self.assertEqual(modular_json_envelope('[]\n\nFirst reason.\n\nSecond reason.', list), '[]')
        original = '{"accept":false}'
        self.assertEqual(modular_json_envelope(original+'\r\n\r\nReason follows.', dict), original)
        for tail in ('\nNo blank line.', '\n\n{}', '\n\nUse [] instead.',
                     '\n\nReason.\nA second line.', '\n\n```json\n[]\n```'):
            raw = '[]'+tail
            self.assertEqual(modular_json_envelope(raw, list), raw)

    def test_empty_analysis_can_keep_its_json_before_one_bold_note(self):
        note = '\n\n**Basis for empty result:** No failure in task `35`.'
        self.assertEqual(modular_json_envelope('[]' + note, list), '[]')
        for raw, expected in (
            ('[{}]' + note, list),
            ('{"accept":false}' + note, dict),
            ('[]' + note + ' Use [{"target":"other.py"}] instead.', list),
            ('[]' + note + '\n\n[]', list),
            ('[]' + note + '\n\n```json\n[]\n```', list),
        ):
            self.assertEqual(modular_json_envelope(raw, expected), raw)

    def test_only_unambiguous_existing_json_is_retained(self):
        self.assertEqual(unique_json_suffix('No justified findings.\n\n[]',list),'[]')
        raw='Reject the change.\n{"accept": false, "reason": "Keep \\"x\\" and {} literal."}'
        expected=json.loads(raw.split('\n',1)[1])
        self.assertEqual(json.loads(unique_json_suffix(raw,dict)),expected)
        self.assertFalse(expected['accept'])
        for text,kind in [('No findings.',list),('[]\n{}',dict),('[]\nFinal explanation',list),
                          ('Analysis\n{"accept":false}',list),('Inline []',list),
                          ('First\n{"accept":true}\nFinal\n{"accept":false}',dict),
                          ('Explanation\n```json\n[]\n```',list)]:
            self.assertEqual(unique_json_suffix(text,kind),text)
        nested='Explanation\n[\n {"task_ids": ["a"], "change": "example [x]"}\n]'
        self.assertEqual(json.loads(unique_json_suffix(nested,list)),json.loads(nested.split('\n',1)[1]))

    def test_completed_history_is_unchanged_then_rejected_native_finding_is_retried(self):
        class Recovery(NS):
            @property
            def replaying_original(self):
                return bool({'first', 'last'} & self.pending.keys())
        state=Recovery(pending={"first":1,"last":1,"already_paid_retry":1}, original_error="finding must cite an editable file and supplied tasks")
        prompts=[]
        async def original(prompt,working_dir=None):
            prompts.append(prompt)
            if state.pending:
                key=next(iter(state.pending))
                del state.pending[key]
                if key=='already_paid_retry':return NS(status='finished',output='[]')
                return NS(status="finished",output='[{"target":"absent","task_ids":["unknown"],"rationale":"r","change":"c"}]')
            return NS(status="finished",output="[]")
        with tempfile.TemporaryDirectory() as tmp:
            worker=NS(_run=original)
            bind_modular_json_suffix(worker,tmp,replay_contract=True,prefix=state)
            historical=asyncio.run(worker._run('[ModularRSI: analyze]'))
            self.assertIn('absent',historical.output)
            self.assertEqual(asyncio.run(worker._run('[ModularRSI: analyze]')).output,'[]')
            self.assertEqual(len(prompts),3)
            self.assertEqual(state.pending,{})
            self.assertIn(state.original_error,prompts[-1])

    def test_prefix_only_asks_again_for_an_ambiguous_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            for raw, calls in [('Explanation.\n[]', 1), ('[{"target":"x"}]', 2), ('[]\n\n{"note":"no evidence"}', 2),
                               (chr(96)*3+'\n[]\n'+chr(96)*3, 1)]:
                @dataclass
                class Result:
                    output: str
                    status: str = 'finished'
                original = AsyncMock(side_effect=[Result(raw),Result('[]')])
                worker = NS(_run=original)
                bind_modular_json_suffix(worker, tmp, envelope=True, replay_contract=True)
                value = asyncio.run(worker._run('[ModularRSI: analyze]'))
                self.assertIn(value.output, ('[]',raw))
                self.assertEqual(original.await_count, calls)

    def test_editing_other_methods_and_original_decision_are_preserved(self):
        @dataclass
        class Result:
            output:str
            status:str='finished'
        raw='Reasoning.\n{"accept":false,"reason":"out of scope"}'
        with tempfile.TemporaryDirectory() as tmp:
            original=AsyncMock(return_value=Result(raw));worker=NS(_run=original)
            bind_modular_json_suffix(worker,Path(tmp)/'receipts')
            for prompt,workdir in [('[ModularRSI: edit]','checkout'),('[Other: review]',None),('[ModularRSI: review]','checkout')]:
                self.assertEqual(asyncio.run(worker._run(prompt,workdir)).output,raw)
            result=asyncio.run(worker._run('[ModularRSI: review]\nEvidence'))
            self.assertFalse(json.loads(result.output)['accept'])
            record=json.loads((Path(tmp)/'receipts/000001.json').read_text())
            self.assertEqual(record['raw_output'],raw);self.assertEqual(record['model_calls_added'],0)
            self.assertEqual(original.await_count,4)
