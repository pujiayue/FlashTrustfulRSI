import base64
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from trustrsi.evidence.final_answer import EditorFinalAnswer


class EditorFinalAnswerTest(TestCase):
    def test_reuses_files_and_history_but_never_executes_tools(self):
        with TemporaryDirectory() as temp:
            run = Path(temp)
            old = run / "invocations/worker-000002"
            old.mkdir(parents=True)
            messages = [
                {"role": "system", "content": "editor"},
                {"role": "user", "content": "task"},
                {"role": "assistant", "content": "previous turn"},
                {"role": "user", "content": "final response only"},
            ]
            (old / "input.json").write_text(
                json.dumps({"editing": True, "config": {"max_turns": 1}})
            )
            files = {
                "answer.txt": {
                    "data": base64.b64encode(b"edit").decode(),
                    "mode": 0o644,
                }
            }
            native = {
                "turns": 1,
                "stop_reason": "llm_error: model returned no final answer text",
                "messages": messages + [{"role": "assistant", "content": ""}],
                "usage": [{"call_id": "official-id"}],
            }
            (old / "result.json").write_text(
                json.dumps(
                    {"document": {"edited_files": files, "native_result": native}}
                )
            )
            (run / "provider-chat").mkdir()
            with sqlite3.connect(run / "provider-chat/deepseek-debug.sqlite3") as db:
                db.execute("CREATE TABLE calls(call_id, status, request, response)")
                db.execute(
                    "INSERT INTO calls VALUES (?,?,?,?)",
                    (
                        "worker-000002-0002",
                        "success",
                        json.dumps({"messages": messages, "tool_choice": "none"}),
                        json.dumps(
                            {
                                "id": "official-id",
                                "choices": [
                                    {
                                        "finish_reason": "stop",
                                        "message": {
                                            "content": "text<｜｜DSML｜｜calls>..."
                                        },
                                    }
                                ],
                            }
                        ),
                    ),
                )
            tail = EditorFinalAnswer(run, old.name, 2)
            out = run / "new"
            out.mkdir()
            tail.restore(out)
            self.assertEqual((out / "answer.txt").read_bytes(), b"edit")
            call = tail.bind(lambda _, body, request_id: body, out)
            body = {"messages": messages[:2] + messages[-1:], "tool_choice": "none"}
            self.assertEqual(call("chat", body, "new")["messages"][:-1], messages[:-1])
            with self.assertRaises(ValueError):
                call("chat", dict(body, tools=["shell"]), "new")
            with self.assertRaises(ValueError):
                tail.verify_export({"edited_files": {}, "native_result": {"turns": 0}})
            resumed = {
                "native_result": {"turns": 0},
                "edited_files": {
                    "answer.txt": {
                        "unchanged_sha256": sha256(b"edit").hexdigest(),
                        "mode": 0o644,
                    }
                },
            }
            tail.verify_export(resumed)
            self.assertEqual(resumed["edited_files"], files)


class DigestFinalizerTests(TestCase):
    def test_original_trace_history_is_bound_to_an_answer_only_retry(self):
        from unittest.mock import Mock
        from trustrsi.evidence.final_answer import DigestEvidenceCorrection
        reply=DigestEvidenceCorrection.__new__(DigestEvidenceCorrection)
        reply.first=[{'role':'system','content':'native worker'},{'role':'user','content':'digest'}]
        reply.history=[*reply.first,{'role':'tool','content':'observed trace excerpt'}]
        reply.reason='quote not present in trace'
        reply.witness={'trace_sha256':'a'*64}
        import tempfile
        with tempfile.TemporaryDirectory() as dest:
            model=Mock()
            send=reply.bind(model,Path(dest))
            native={'messages':[*reply.first,{'role':'user','content':'finalize'}], 'tool_choice':'none'}
            with self.assertRaisesRegex(ValueError,'differs'):
                send('chat',{**native,'tools':[{'type':'function'}]},'k')
            model.assert_not_called()
            send('chat',native,'k')
            self.assertEqual(model.call_args.args[1]['messages'][:-1],reply.history)
            self.assertIn(reply.reason,model.call_args.args[1]['messages'][-1]['content'])
