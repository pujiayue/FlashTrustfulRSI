import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from trustrsi.integrations.flashrsi.workers import (
    unique_json_suffix, bind_modular_json_suffix, modular_json_envelope, identical_json_repeat,
)


class WorkerSurfaceTests(unittest.TestCase):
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
