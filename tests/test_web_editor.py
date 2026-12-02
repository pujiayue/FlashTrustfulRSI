from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from trustrsi.integrations.flashrsi.web_editor import WebEditorArchive, WebEditorPrefix


class WebEditorTests(unittest.IsolatedAsyncioTestCase):
    async def test_wrong_snapshot_does_not_consume_or_execute_cached_web_task(self):
        archive=WebEditorArchive();task=SimpleNamespace(task_id='dev');archive.ready=deque([('old',task,'real-zero-score')]);archive.witnesses={}
        async def runtime(*args):self.fail('Cached task must not invoke a new actor')
        run=archive.bind(runtime)
        with self.assertRaisesRegex(ValueError,'order changed'):await run(SimpleNamespace(snapshot=SimpleNamespace(id='wrong')),task)
        self.assertEqual(await run(SimpleNamespace(snapshot=SimpleNamespace(id='old')),task),'real-zero-score')

    async def test_changed_grade_receipt_prevents_replay(self):
        with TemporaryDirectory() as directory:
            p=Path(directory)/'grade';p.write_text('changed')
            archive=WebEditorArchive();task=SimpleNamespace(task_id='dev');archive.ready=deque([('old',task,'cached')]);archive.witnesses={str(p):'0'*64}
            async def runtime(*args):self.fail('No inference')
            with self.assertRaisesRegex(ValueError,'evidence changed'):await archive.bind(runtime)(SimpleNamespace(snapshot=SimpleNamespace(id='old')),task)
            self.assertEqual(len(archive.ready),1)

    async def test_formal_recipe_rejected_before_replaying_a_judge(self):
        binding=dict(directory='/unread',manifest_sha256='unchanged',web_editor_prefix=True,editor_rejection='worker-000001')
        manifest=dict(scope='formal',formal_data_used=True)
        with patch('trustrsi.integrations.flashrsi.web_editor.read',return_value=manifest),patch('trustrsi.integrations.flashrsi.web_editor.digest',return_value='unchanged'), \
                patch.object(WebEditorArchive,'prepare') as prepare:
            with self.assertRaisesRegex(ValueError,'sealed public'):await WebEditorPrefix.prepare(binding,{},'image','revision')
            prepare.assert_not_called()
