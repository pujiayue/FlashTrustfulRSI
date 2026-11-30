from copy import deepcopy
from hashlib import sha256
import json
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from zipfile import ZipFile


class WorkbookFindingRetryTests(unittest.TestCase):
    def test_only_missing_change_field_can_retry_with_no_tools(self):
        from trustrsi.integrations.flashrsi.rse_editor import _MissingFindingField

        finding = {'target': 'cells.md', 'task_ids': ['q1'], 'rationale': 'The formula was copied.'}
        prompt = (
            '[ModularRSI: analyze]\nModule: tool_use\n'
            'Editable module files: ["cells.md"]\n'
            'Contrastive task evidence: [{"task_id":"q1"}]'
        )
        name = 'worker-000007'
        messages = [{'role': 'user', 'content': prompt}]
        with TemporaryDirectory() as tmp:
            run = Path(tmp)
            record = run / 'invocations' / name
            record.mkdir(parents=True)
            (record / 'input.json').write_text(json.dumps({'editing': False, 'prompt': prompt}))

            def archived(item):
                answer = json.dumps([item])
                (record / 'result.json').write_text(json.dumps({'document': {'native_result': {
                    'stop_reason': 'completed', 'answer': answer,
                }}}))
                return [(name + '-0001', {'messages': messages}, {'choices': [
                    {'finish_reason': 'stop', 'message': {'content': answer}},
                ]}, 1, 1, 'request-hash')]

            retry = _MissingFindingField(run, name, archived(finding))
            call = Mock(return_value={'reply': True})
            transport = retry.bind(call, record)
            body = {'messages': [*messages, {'role': 'user', 'content': 'Finish'}], 'tool_choice': 'none'}
            with self.assertRaisesRegex(ValueError, 'changed the original evidence'):
                transport('chat', {**body, 'tools': [{'name': 'write'}]})
            call.assert_not_called()
            self.assertEqual(transport('chat', body), {'reply': True})
            actual = call.call_args.args[1]
            self.assertEqual(actual['messages'][:1], messages)
            self.assertIn('required change field', actual['messages'][-1]['content'])
            with self.assertRaisesRegex(ValueError, 'missing only its change field'):
                _MissingFindingField(run, name, archived({**finding, 'task_ids': ['unseen']}))


class WorkbookSubmissionReplayTests(unittest.TestCase):
    def test_replayed_submission_allows_only_the_declared_workbook_delivery(self):
        from trustrsi.integrations.flashrsi.rse_audit_delivery import _checked_submit_reply

        def reply(command):
            return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "function": {"name": "bash", "arguments": json.dumps({"command": command})},
            }]}}]}

        absolute = "python /workspace/environment/tool.py workbook_submit '{}'"
        relative = "cd /workspace && python environment/tool.py workbook_submit '{}'"
        for command in (absolute, relative):
            response = reply(command)
            self.assertIs(_checked_submit_reply(response), response)
        with self.assertRaisesRegex(ValueError, "declared workbook submission"):
            _checked_submit_reply(reply(relative.replace("workbook_submit", "workbook_read")))

    def test_only_save_metadata_may_change_in_a_reconstructed_submission(self):
        from trustrsi.integrations.flashrsi.rse_budget import same_workbook

        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            def workbook(name, modified, cell, author='original'):
                path = root / name
                with ZipFile(path, 'w') as archive:
                    archive.writestr('docProps/core.xml',
                                     '<core xmlns:dcterms="http://purl.org/dc/terms/">'
                                     f'<dcterms:modified>{modified}</dcterms:modified><author>{author}</author></core>')
                    archive.writestr('xl/worksheets/sheet1.xml', cell)
                return path

            original = workbook('original.xlsx', '2026-11-29', '<cell>4</cell>')
            self.assertTrue(same_workbook(original, workbook('resaved.xlsx', '2026-11-30', '<cell>4</cell>')))
            self.assertFalse(same_workbook(original, workbook('different.xlsx', '2026-11-30', '<cell>5</cell>')))
            self.assertFalse(same_workbook(original, workbook('author.xlsx', '2026-11-30', '<cell>4</cell>', 'other')))


NATIVE_AVAILABLE = find_spec('flashrsi') is not None
if NATIVE_AVAILABLE:
    from flashrsi.core import Trajectory
    from trustrsi.api import create_benchmark
    from trustrsi.benchmarks.rse_spreadsheet import (
        COUNTS, PHASES, SCORER_SHA256, SOURCE, VERSIONS, RSESpreadsheet, SpreadsheetRelease,
    )


@unittest.skipUnless(NATIVE_AVAILABLE, 'FlashRSI is optional')
class RSESpreadsheetTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.roster = self.root / 'n80.json'
        self.clean = self.root / VERSIONS['clean']
        (self.clean / 'assets').mkdir(parents=True)
        self.input = self.clean / 'assets/input.xlsx'
        self.input.write_bytes(b'original workbook')
        golden = b'frozen reference workbook'
        name = f'assets/{sha256(golden).hexdigest()}.xlsx'
        (self.clean / name).write_bytes(golden)
        self.rows = {phase: [
            {'task_id': f'{SOURCE}::{phase}-{i}', 'question': 'Sum cell A1',
             'target': {'golden_workbook_uri': name, 'answer_position': 'B2'},
             'assets': [{'name': 'input.xlsx', 'path': 'assets/input.xlsx'}],
             'metadata': {'group_id': phase}}
            for i in range(count)] for phase, count in COUNTS.items()}
        self.roster.write_text(json.dumps({'tasks': {SOURCE: [row['task_id'] for row in self.rows['test']]}}))
        (self.clean / 'native_tasks.json').write_text(json.dumps([
            {'id': row['task_id'].split('::')[1], 'answer_position': 'B2',
             'instruction_type': 'Cell-Level Manipulation'} for rows in self.rows.values() for row in rows]))
        for condition, release in VERSIONS.items():
            folder = self.root / release
            (folder / 'splits').mkdir(parents=True)
            (folder / 'dataset.json').write_text(json.dumps({'source': SOURCE, 'version': release}))
            self.write_splits(condition)
        self.noisy = self.root / VERSIONS['N-Evid'] / 'assets/variant.xlsx'
        self.noisy.parent.mkdir()
        self.noisy.write_bytes(b'author evidence workbook')

    def write_splits(self, condition, mutate=None):
        for phase, filename in PHASES.items():
            rows = deepcopy(self.rows[phase])
            for row in rows:
                if condition == 'N-Inst':
                    row['metadata']['noise'] = {'prompt': 'Extra note. ' + row['question']}
                if condition == 'N-Evid':
                    row['metadata']['noise'] = {'resources': [
                        {'replaces': 'assets/input.xlsx', 'path': 'assets/variant.xlsx'}]}
            if mutate and phase == 'test':
                mutate(rows[0])
            (self.root / VERSIONS[condition] / 'splits' / f'{filename}.jsonl').write_text(
                ''.join(json.dumps(row) + '\n' for row in rows))

    def test_uses_matched_author_prompt_and_workbook(self):
        data = SpreadsheetRelease(self.root, self.roster)
        key = self.rows['test'][0]['task_id']
        base, prompt, sheet = [data.episode('test', condition, key) for condition in VERSIONS]
        self.assertEqual(prompt['question'], 'Extra note. Sum cell A1')
        self.assertEqual(sheet['question'], base['question'])
        self.assertEqual(prompt['assets'], base['assets'])
        self.assertEqual(sheet['assets'], {'input.xlsx': self.noisy})
        self.assertEqual(prompt['golden'], sheet['golden'])
        self.assertEqual(len(data.fingerprints), 9)

    def test_learner_receives_only_complete_read_observations_before_edits(self):
        from trustrsi.integrations.flashrsi.rse_learning import learning_view

        sheet = {"name": "workbook_sheets", "arguments": {}, "result": {"sheets": ["Observed"]}}
        failed = {"name": "workbook_read", "arguments": {"sheet": "Missing"}, "result": {"error": "Missing"}}
        edit = {"name": "workbook_edit", "arguments": {}, "result": {"written": ["A1"]}}
        later = {"name": "workbook_read", "arguments": {}, "result": {"cells": {"A1": "After edit"}}}
        text, observations = learning_view("Submitted", [sheet, failed, edit, later])
        self.assertEqual(observations, [sheet])
        self.assertEqual(json.loads(text), {"actor_answer": "Submitted", "observed_workbook_reads": [sheet]})
        oversized = {**later, "result": {"cells": {"A1": "x" * 4096}}}
        self.assertEqual(learning_view("Submitted", [sheet, oversized])[1], [sheet])
        with self.assertRaisesRegex(ValueError, "No recorded read-only"):
            learning_view("Submitted", [failed, edit, later])

    def test_missing_delivery_reuses_matching_context_and_submits_through_the_named_tool(self):
        from trustrsi.integrations.flashrsi.rse_delivery import _DeliveryTail

        tools = [{"type": "function", "function": {"name": name}} for name in ("workbook_read", "workbook_submit")]
        common = {"model": "deepseek-flash", "max_tokens": 64, "stream": False, "thinking": {"type": "disabled"}}
        archived = {**common, "messages": [], "tools": tools, "tool_choice": "auto"}
        messages = [{"role": "tool", "tool_call_id": "read", "content": "sealed observation"}]
        clipped = {**common, "messages": messages, "tool_choice": "none"}
        calls = [("first", archived, {"id": "original"}, 0, 0, "sealed"),
                 ("deadline", clipped, {}, 0, 0, "old"), ("fallback", clipped, {}, 0, 0, "old")]
        seen = []

        def invoke(protocol, body, request_id):
            seen.append((protocol, body, request_id))
            return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
                {"function": {"name": "workbook_submit", "arguments": "{}"}},
            ]}}]}

        tail = _DeliveryTail({}, calls, 64)
        out = self.root / "source-000001"
        out.mkdir()
        replay = tail.bind(invoke, out)
        self.assertEqual(replay("chat", archived, "source-000001-0001"), {"id": "original"})
        with self.assertRaisesRegex(ValueError, "changed the archived workbook context"):
            replay("chat", archived, "source-000001-0002")
        self.assertFalse(seen)
        actual = {**archived, "messages": messages}
        replay("chat", actual, "source-000001-0002")
        (protocol, request, call), = seen
        self.assertEqual((protocol, call), ("chat", "source-000001-0002"))
        self.assertEqual(request["messages"][:-1], messages)
        self.assertEqual(request["tools"], tools[1:])
        self.assertEqual(request["tool_choice"]["function"]["name"], "workbook_submit")

    def test_feedback_variants_keep_case_identity_and_only_touch_the_learning_view(self):
        from trustrsi.protocols.studies.noise import ace_evidence_section, change_feedback_records

        cases = [{"task_id": key, "input": key, "ground_truth": None, "output": "done",
                  "scores": {"hard_restriction": score}} for key, score in [("left", 0), ("right", 1)]]
        text = "[ACE: reflect]\nQuestion and traces:\n" + json.dumps(cases) + "\n\nCurrent playbook: initial"
        _, observed, _ = ace_evidence_section(text)
        self.assertTrue(change_feedback_records(observed, "N-Bind"))
        self.assertEqual([r["task_id"] for r in observed], ["left", "right"])
        self.assertEqual([r["scores"]["hard_restriction"] for r in observed], [1, 0])
        self.assertEqual([r["scores"]["hard_restriction"] for r in cases], [0, 1])
        self.assertTrue(change_feedback_records(observed, "N-Rec"))
        self.assertNotIn("output", observed[0])
        self.assertEqual(observed[1]["output"], "done")

    def test_rejects_moved_roster_and_changed_target(self):
        self.write_splits('N-Evid', lambda row: row['target'].update(answer_position='C2'))
        with self.assertRaisesRegex(ValueError, 'preserve each split and grading target'):
            SpreadsheetRelease(self.root, self.roster)
        self.write_splits('N-Evid')
        self.roster.write_text(json.dumps({'tasks': {SOURCE: [row['task_id'] for row in self.rows['train']]}}))
        with self.assertRaisesRegex(ValueError, 'differ from the author n80 roster'):
            SpreadsheetRelease(self.root, self.roster)

    def test_grade_requires_bound_verifier_receipt_and_keeps_answer_private(self):
        key = self.rows['test'][0]['task_id']
        benchmark = create_benchmark({'name': RSESpreadsheet.name, 'root': str(self.root),
                                      'roster': str(self.roster), 'ids': {'test': [key]}, 'conditions': {}})
        (task,) = benchmark.load()['test']
        self.assertNotIn('target', task.metadata)
        self.assertNotIn('golden', task.metadata)
        receipt = {'type': 'RSEWorkbookVerifier', 'task_id': key,
                   'task_checksum': task.metadata['task_checksum'], 'scorer_sha256': SCORER_SHA256,
                   'passed': True, 'workbook_sha256': 'a' * 64}
        graded, = benchmark.grade([Trajectory(task=task, status='finished', messages=(receipt,))])
        self.assertEqual(graded.metrics, {'hard_restriction': 1.0})
        receipt['task_checksum'] = 'b' * 64
        with self.assertRaisesRegex(ValueError, 'Invalid workbook score receipt'):
            benchmark.grade([Trajectory(task=task, status='finished', messages=(receipt,))])
