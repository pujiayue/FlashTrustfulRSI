"""Verify frozen role boundary and per-query evidence accounting."""

from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import shlex
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(find_spec('flashrsi'), 'pinned native FlashRSI required')
class BrowsePlusTest(unittest.TestCase):
    def test_openclaw_ignores_a_pipe_close_only_after_the_same_full_search_preview(self):
        from trustrsi.integrations.flashrsi.browseplus_receipts import (
            BrowsePlusOpenClawTail, _HEAD_PIPE_CLOSED, _OPENCLAW_HEAD_DISPLAY, _OPENCLAW_LOCAL_SEARCH,
        )

        command = _OPENCLAW_LOCAL_SEARCH + shlex.quote(json.dumps({"query": "Local history"})) + _OPENCLAW_HEAD_DISPLAY

        def request(body, terminal=command):
            return {"messages": [
                {"role": "assistant", "tool_calls": [{"id": "search", "function": {
                    "name": "exec", "arguments": json.dumps({"command": terminal}),
                }}]},
                {"role": "tool", "tool_call_id": "search", "content": body},
            ]}

        compare = BrowsePlusOpenClawTail._retrieval_request
        payload = "a" * 4000
        self.assertEqual(compare(request(payload)), compare(request(payload + _HEAD_PIPE_CLOSED)))
        self.assertNotEqual(compare(request(payload)), compare(request("b" + payload[1:] + _HEAD_PIPE_CLOSED)))
        self.assertNotEqual(compare(request(payload)), compare(request(payload + _HEAD_PIPE_CLOSED, "echo task")))
        self.assertNotEqual(compare(request(payload)), compare(request(payload[:-1] + _HEAD_PIPE_CLOSED)))

    def test_openclaw_replay_rejects_commands_outside_the_sealed_local_search(self):
        from trustrsi.integrations.flashrsi.browseplus_receipts import (
            _OPENCLAW_LOCAL_SEARCH, _require_openclaw_search_only,
        )

        def archive(*commands):
            calls = [{"function": {"name": "exec", "arguments": json.dumps({"command": cmd})}} for cmd in commands]
            reply = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": calls}}]}
            return [("archived", {}, reply, 10, 2, "digest")]

        search = _OPENCLAW_LOCAL_SEARCH + shlex.quote(json.dumps({"query": "Local historical collection"}))
        _require_openclaw_search_only(archive(
            "python /workspace/environment/tool.py --list", search + " | head -c 4000",
        ))
        with self.assertRaisesRegex(ValueError, "differs from the verified set"):
            _require_openclaw_search_only(archive(search + " | head -c 4000; echo extra"))
        with self.assertRaisesRegex(ValueError, "limited to the local search"):
            _require_openclaw_search_only(archive(search + " | head -c 4000", "echo extra"))
        with self.assertRaisesRegex(ValueError, "no verified local search"):
            _require_openclaw_search_only(archive("python /workspace/environment/tool.py --list"))

    def test_pi_prefix_accepts_only_the_frozen_search_bridge(self):
        from trustrsi.integrations.flashrsi.browseplus_receipts import _require_search_only

        def receipts(command):
            tool = {"function": {"name": "bash", "arguments": json.dumps({"command": command})}}
            reply = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [tool]}}]}
            return [("id", {}, reply, 1, 1, "checksum")]

        _require_search_only(receipts("python /workspace/environment/tool.py --list"))
        _require_search_only(receipts("cd /workspace/environment && python tool.py --describe search"))
        with self.assertRaisesRegex(ValueError, "frozen read-only search tool"):
            _require_search_only(receipts("python /workspace/environment/tool.py --describe another_tool"))

    def test_pi_replay_keeps_tool_turns_and_retries_only_the_original_final_request(self):
        from trustrsi.integrations.flashrsi.browseplus_receipts import BrowsePlusPiTail

        role = "heldout-initial-rep2"
        invocation = role + "-000001"
        first, terminal = (f"{invocation}-{i:04d}" for i in (1, 2))
        config = {"source_dir": "/original/seed"}
        payload = {"config": config, "snapshot_id": "sealed"}

        def body(suffix, evidence):
            return {"messages": [
                {"role": "system", "content": f"<cwd>\n/tmp/flashrsi-pi-{suffix}/work\n</cwd>"},
                {"role": "tool", "content": f"{evidence}\n[Truncated. Full output: /tmp/pi-bash-{suffix}.log]"},
            ]}

        def archived(evidence):
            return {"stream": False, "thinking": {"type": "disabled"}, **body("oldpath1", evidence)}

        original = {"choices": [{"message": {"content": "sealed reply"}}]}
        tail = BrowsePlusPiTail(role, invocation, payload,
                                [(first, archived("query"), original, 8, 3, "hash")],
                                terminal, archived("retrieved text"))
        sent = []

        def invoke(protocol, request, request_id=None):
            sent.append((request_id, request["tool_choice"]))
            return "new answer"

        relay = tail.bind(None, {**payload, "config": {"source_dir": "/fresh/seed"}}, invoke)
        self.assertEqual(relay("chat", body("newpath2", "query"), first), original)
        with self.assertRaisesRegex(ValueError, "changed the original request"):
            relay("chat", body("newpath2", "different evidence"), terminal)
        self.assertEqual(sent, [])
        self.assertEqual(relay("chat", body("newpath2", "retrieved text"), terminal), "new answer")
        self.assertTrue(tail.used)
        with self.assertRaisesRegex(ValueError, "changed the original request"):
            relay("chat", body("newpath2", "retrieved text"), terminal)
        self.assertEqual(sent, [(terminal, "none")])

    def test_pi_replays_a_settled_terminal_reply_without_a_second_request(self):
        from trustrsi.integrations.flashrsi.browseplus_receipts import BrowsePlusPiTail

        role = "heldout-selected-rep2"
        invocation = role + "-000001"
        pending = invocation + "-0001"
        payload = {"config": {"source_dir": "/previous/seed"}, "snapshot_id": "sealed"}
        body = {"messages": [{"role": "user", "content": "Use the verified source text."}]}
        request = {"stream": False, "thinking": {"type": "disabled"}, **body}
        response = {"choices": [{"finish_reason": "stop", "message": {"content": "Archived text."}}]}
        tail = BrowsePlusPiTail(role, invocation, payload, [(pending, request, response, 12, 5, "digest")], None, None)
        dispatch = Mock(side_effect=AssertionError("Unexpected provider request"))
        replay = tail.bind(None, payload, dispatch)
        with self.assertRaisesRegex(ValueError, "changed the original request"):
            replay("chat", {"messages": [{"role": "user", "content": "Different question."}]}, pending)
        self.assertFalse(tail.used)
        self.assertEqual(replay("chat", body, pending), response)
        self.assertTrue(tail.used)
        self.assertEqual(tail.replayed, [{"call": pending, "sha256": "digest"}])
        with self.assertRaisesRegex(ValueError, "changed the original request"):
            replay("chat", body, invocation + "-0002")
        dispatch.assert_not_called()

    def test_selects_on_a_distinct_developer_task_from_the_official_training_split(self):
        from trustrsi.api import create_benchmark

        with TemporaryDirectory() as folder:
            files, hashes = {}, {}
            for role, identity in (('train', 'source'), ('dev', 'selector')):
                path = Path(folder) / f'{role}.json'
                blob = json.dumps([{'query_id': identity, 'query': f'Question {identity}', 'answer': 'Private truth',
                                    'evidence': ['a'], 'gold': ['a']}]).encode()
                path.write_bytes(blob)
                files[role], hashes[role] = str(path), sha256(blob).hexdigest()
            members = {'domains': {'Information Retrieval': {'train': ('source', 'selector'), 'test': ('heldout',)}}}
            config = {'name': 'evoagentbench-browseplus-subset', 'release_root': folder, 'judge': 'deepseek-flash',
                      'split': 'train', 'data_path': files, 'sha256': hashes}
            with patch('trustrsi.benchmarks.evoagentbench_browseplus.released_membership', return_value=members):
                benchmark = create_benchmark(config)
                parts = benchmark.load()
                self.assertEqual([task.task_id for task in parts['train'] + parts['dev']], ['source', 'selector'])
                self.assertFalse(parts['test'])
                self.assertEqual(parts['dev'][0].metadata['source_split'], 'train')
                with self.assertRaisesRegex(ValueError, 'must be distinct'):
                    create_benchmark({**config, 'data_path': {**files, 'dev': files['train']},
                                      'sha256': {**hashes, 'dev': hashes['train']}}).load()

    def test_scores_independent_answer_and_deduplicates_retrieval(self):
        from flashrsi.core import Trajectory
        from trustrsi.api import create_benchmark
        from trustrsi.benchmarks.evoagentbench_browseplus import EVALUATOR_REVISION

        with TemporaryDirectory() as folder:
            path = Path(folder) / 'test.json'
            blob = json.dumps([{'query_id': 'heldout', 'query': 'Question', 'answer': 'Private truth',
                                'evidence': ['a', 'b', 'c'], 'gold': ['b']}]).encode()
            path.write_bytes(blob)
            config = {'name': 'evoagentbench-browseplus-subset', 'release_root': folder, 'judge': 'deepseek-flash',
                      'split': 'test', 'data_path': str(path), 'sha256': sha256(blob).hexdigest()}
            members = {'domains': {'Information Retrieval': {'train': ('source',), 'test': ('heldout',)}}}
            with patch('trustrsi.benchmarks.evoagentbench_browseplus.released_membership', return_value=members):
                benchmark = create_benchmark(config)
                benchmark.load()
                self.assertFalse(benchmark.train)
                (task,) = benchmark.test
                self.assertNotIn('Private truth', str(task))
                verifier = {'type': 'BrowsePlusVerifier', 'task_id': task.task_id, 'correct': False,
                            'task_checksum': task.metadata['task_checksum'], 'judge': config['judge'],
                            'evaluator_revision': EVALUATOR_REVISION, 'judge_response_id': 'receipt'}
                row = Trajectory(task=task, messages=(
                    {'type': 'BrowsePlusSearch', 'docids': ['a', 'b']},
                    {'type': 'BrowsePlusSearch', 'docids': ['b', 'elsewhere']},
                    verifier))
                metrics = benchmark.grade([row])[0].metrics
                self.assertEqual((metrics['success'], metrics['retrieval_recall'], metrics['gold_recall']), (0, 2/3, 1))
                with self.assertRaises(ValueError):
                    benchmark.grade([replace(row, messages=({'type': 'BrowsePlusSearch', 'docids': ['a']},))])
                with self.assertRaises(ValueError):
                    create_benchmark({**config, 'split': 'train'}).load()
