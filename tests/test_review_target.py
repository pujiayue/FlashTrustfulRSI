"""Never turn a schema correction into a new native acceptance decision."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from trustrsi.evidence.worker_reply import SealedWorkerReply, _review_target


ERROR = 'ModularRSI review requires boolean accept and non-empty reason'


def prompt(target='skills/example/SKILL.md', changed=None):
    return ('[ModularRSI: review]\nModule: skill\nFindings: '
            + json.dumps([{'target': target}]) + '\nProposed source changes: '
            + json.dumps([{'path': changed or target, 'diff': '- before\n+ after'}])
            + '\n\nReturn JSON only: exactly accept and reason.')


class ReviewTargetTests(unittest.TestCase):
    def test_keeps_both_decisions_and_the_entire_reason(self):
        for accept in (True, False):
            review = {'accept': accept, 'reason': '保留原话 "quote"\n第二行',
                      'target': 'skills/example/SKILL.md'}
            self.assertEqual(json.loads(_review_target(json.dumps(review), ERROR, prompt())),
                             {k: review[k] for k in ('accept', 'reason')})

    def test_requires_agreement_with_both_finding_and_diff(self):
        raw = json.dumps({'accept': True, 'reason': 'why', 'target': 'skills/example/SKILL.md'})
        for context in (prompt('other.py'), prompt(changed='other.py'), prompt().replace('Findings:', 'Evidence:')):
            with self.subTest(context=context), self.assertRaises(ValueError):
                _review_target(raw, ERROR, context)

    def test_does_not_supply_or_coerce_native_fields(self):
        valid = {'accept': True, 'reason': 'why', 'target': 'skills/example/SKILL.md'}
        for invalid in ({**valid, 'accept': 'true'}, {**valid, 'reason': ' '},
                        {k: v for k, v in valid.items() if k != 'accept'},
                        {**valid, 'note': 'extra'}, {**valid, 'target': '../outside'}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _review_target(json.dumps(invalid), ERROR, prompt())
        with self.assertRaises(ValueError):
            _review_target(json.dumps(valid), 'different failure', prompt())

    def test_rejects_duplicate_json_fields(self):
        with self.assertRaises(ValueError):
            _review_target('{"accept":true,"accept":false,"reason":"why",'
                           '"target":"skills/example/SKILL.md"}', ERROR, prompt())

    def test_sealed_correction_stays_bound_to_the_official_final_reply(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary)
            folder = run / 'invocations/worker-000012'
            folder.mkdir(parents=True)
            raw = json.dumps({'accept': False, 'reason': 'preserve rejection', 'target': 'skills/example/SKILL.md'})
            document = {'native_result': {'stop_reason': 'completed', 'answer': raw}}
            (folder / 'input.json').write_text(json.dumps({'prompt': prompt()}))
            (folder / 'result.json').write_text(json.dumps({'document': document}))
            reply = {'choices': [{'finish_reason': 'stop', 'message': {'content': raw}}]}
            rows = [('worker-000012-0001', {}, reply, 1, 1, 'original-request-hash')]
            with patch('trustrsi.evidence.worker_reply.settled', return_value=iter(rows)):
                sealed = SealedWorkerReply.load(run, folder.name, 'extra_review_target', ERROR)
            repaired, proof = sealed.repair(document)
            self.assertFalse(json.loads(repaired['native_result']['answer'])['accept'])
            self.assertEqual(proof['model_calls_added'], 0)
            reply['choices'][0]['message']['content'] = '{}'
            with patch('trustrsi.evidence.worker_reply.settled', return_value=iter(rows)), self.assertRaises(ValueError):
                SealedWorkerReply.load(run, folder.name, 'extra_review_target', ERROR)
