from collections import deque
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from trustrsi.core.types import AuditSchedule
from trustrsi.integrations.flashrsi.browsecomp_chat_audit import _normalize_hermes_paths, _terminal_output
from trustrsi.integrations.flashrsi.deepsearch_audit import _sealed_operations
from trustrsi.integrations.flashrsi.runtime import target_config
from trustrsi.integrations.flashrsi.runtime.public_search import PublicSearchTools
from trustrsi.integrations.flashrsi.web_codex_search_replay import _tool_name
from trustrsi.integrations.flashrsi.web_claude_source import WebClaudeSourcePrefix
from trustrsi.integrations.flashrsi.web_research import WebResearchEnvironment
from trustrsi.integrations.flashrsi.web_research_codex_source import _public_operations
from trustrsi.integrations.flashrsi.web_research_completion import _openclaw_public_operations
from trustrsi.integrations.flashrsi.web_research_receipts import _same_judge_usage
from trustrsi.integrations.flashrsi.widesearch_receipts import _codex_audit_prefix


class WebResearchReceiptTests(unittest.IsolatedAsyncioTestCase):
    async def test_claude_source_consumes_cached_grades_before_restarting_native_calls(self):
        prefix = WebClaudeSourcePrefix()
        prefix.episodes = deque([("original", "earlier", "sealed grade")])
        events = []

        async def live(_agent, task):
            events.append(("live", task))
            return "new grade"

        def bind_resume(runtime):
            async def resume(agent, task):
                events.append(("replayed tools", task))
                prefix.tail.resumed = True
                return await runtime(agent, task)
            return resume

        prefix.tail = SimpleNamespace(resumed=False, bind_environment=bind_resume)
        run = prefix.bind(live)
        agent = SimpleNamespace(snapshot=SimpleNamespace(id="original"))
        with self.assertRaisesRegex(ValueError, "order or snapshot changed"):
            await prefix.bind(live)(agent, "wrong task")
        prefix.episodes.append(("original", "earlier", "sealed grade"))
        self.assertEqual(await run(agent, "earlier"), "sealed grade")
        self.assertEqual(events, [])
        self.assertEqual(await run(agent, "interrupted"), "new grade")
        self.assertEqual(await run(agent, "remaining"), "new grade")
        self.assertEqual(events, [("replayed tools", "interrupted"), ("live", "interrupted"), ("live", "remaining")])

    def test_widesearch_codex_replay_requires_a_witness_for_rejected_json(self):
        lookup = "python /workspace/environment/tool.py public_search '{\"query\":\"museum\"}'"
        failed = lookup + "}"
        evidence = "Process exited with code 1\nOutput:\njson.decoder.JSONDecodeError: Extra data"
        self.assertIsNone(_tool_name(failed, evidence))
        with self.assertRaisesRegex(ValueError, "Unexpected command"):
            _tool_name(failed, "Process exited with code 0\nOutput:\n{}")
        self.assertEqual(_tool_name(lookup, ""), ("public_search", {"query": "museum"}))

    def test_widesearch_codex_resume_preserves_the_exact_audit_prefix(self):
        snapshots = {"initial": {"id": "parent"}, "selected": {"id": "child"}}
        schedule = AuditSchedule(repeats=2, frozen_repeats=1)
        with TemporaryDirectory() as temp:
            trust = Path(temp)
            planned, stems, boundary = _codex_audit_prefix(trust, "heldout", schedule, snapshots)
            self.assertEqual((stems[boundary], planned[boundary][2]["id"]), ("heldout-initial", "parent"))
            (trust / "heldout-selected.json").touch()
            with self.assertRaisesRegex(ValueError, "completed prefix"):
                _codex_audit_prefix(trust, "heldout", schedule, snapshots)

            for stem in stems[:4]:
                (trust / f"{stem}.json").touch()
            planned, stems, boundary = _codex_audit_prefix(trust, "heldout", schedule, snapshots)
            self.assertEqual((stems[boundary], planned[boundary][2]["id"]), ("heldout-frozen", "parent"))

    def test_openclaw_replay_accepts_two_sealed_public_calls_only(self):
        bridge = "python environment/tool.py public_search"
        command = f"cd /workspace && {bridge} '{{\"query\":\"first\"}}' && {bridge} '{{\"query\":\"next\"}}'"
        tool = {"id": "read", "function": {"name": "exec", "arguments": json.dumps({"command": command})}}
        response = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [tool]}}]}
        original = [("call", {}, response)]
        evidence = {"role": "tool", "tool_call_id": "read",
                    "content": '{"matches":[{"url":"https://example.org"}]}\n{"matches":[]}'}
        self.assertEqual([r["arguments"]["query"] for r in _openclaw_public_operations(original, {"messages": [evidence]})],
                         ["first", "next"])
        tool["function"]["arguments"] = json.dumps({"command": command.replace("/workspace", "/tmp", 1)})
        with self.assertRaisesRegex(ValueError, "task workspace"):
            _openclaw_public_operations(original, {"messages": [evidence]})

    async def test_failed_target_preserves_complete_tool_observations(self):
        task = SimpleNamespace(task_id="museum", env="browsecomp", question="When did it open?",
                               metadata={"task_checksum": "fixed-task"})
        bench = SimpleNamespace(name="browsecomp", _tasks_by_id={task.task_id: task})
        agent = SimpleNamespace(snapshot=SimpleNamespace(id="fixed-snapshot"))
        observation = {
            "tool": "public_search", "arguments": {"query": "museum opening"},
            "result": {"matches": [{"url": "https://example.org", "snippet": "complete output"}]},
        }

        async def stop_after_search(_agent, _prompt, tools):
            tools.records.append(observation)
            raise RuntimeError("bounded target call failed")

        with TemporaryDirectory() as temp:
            binding = WebResearchEnvironment(SimpleNamespace(
                native_benchmarks=[bench], config={}, directory=temp))
            binding.prepare([task])
            judge = Mock()
            with patch("trustrsi.integrations.flashrsi.web_research.run_with_tools", stop_after_search):
                with self.assertRaisesRegex(RuntimeError, "bounded target call failed"):
                    await binding.run(agent, task, host_judge=judge)
            receipt, = (Path(temp) / "environment-web-research").glob("*.json")
            record = json.loads(receipt.read_bytes())
            self.assertEqual(record["operations"], [observation])
            self.assertEqual(record["status"], "failed_before_native_grading")
            self.assertEqual(record["snapshot_id"], agent.snapshot.id)
            self.assertEqual(record["task_sha256"], "fixed-task")
            self.assertEqual(judge.mock_calls, [])


class WebResearchTests(unittest.TestCase):
    def test_hermes_replay_normalizes_only_the_three_temporary_directories(self):
        def request(tag, question):
            banner = ("Active Hermes profile: default. Other profiles (if any) live under "
                      f"/tmp/checkout-{tag}/profiles/<name>/.\n"
                      f"Current working directory: /tmp/flashrsi-hermes-{tag}/work\n"
                      f"Scratch directory: /tmp/flashrsi-hermes-shell-{tag}/scratch (TMPDIR points here)")
            return {"messages":[{"role":"system","content":banner},{"role":"user","content":question}]}

        original = _normalize_hermes_paths(request("abc12345","Find the museum."))
        self.assertEqual(original,_normalize_hermes_paths(request("def23456","Find the museum.")))
        self.assertNotEqual(original,_normalize_hermes_paths(request("def23456","Find the address.")))

    def test_hermes_replay_requires_complete_successful_shell_output(self):
        result = {"matches":[{"url":"https://example.org/museum"}]}
        envelope = {"output":json.dumps(result),"exit_code":0,"error":None}
        self.assertEqual(_terminal_output(json.dumps(envelope)),result)
        with self.assertRaisesRegex(ValueError,"successful local shell result"):
            _terminal_output(json.dumps({**envelope,"exit_code":1}))
        with self.assertRaises(ValueError):
            _terminal_output(json.dumps({**envelope,"output":"{"}))

    def test_archived_codex_observation_needs_the_read_only_bridge_and_complete_output(self):
        root = "/tmp/isolated-task"
        command = 'python /workspace/environment/tool.py public_search \'{"query":"museum"}\''
        tool = {"type":"function_call","name":"exec_command","call_id":"call"}
        args = {"cmd":command,"sandbox_permissions":"use_default","login":False,
                "tty":False,"workdir":root}
        result = {"matches":[{"url":"https://example.org/museum"}]}
        observation = {"type":"function_call_output","call_id":"call",
                       "output":"Output:\n" + json.dumps(result)}

        def archive(arguments, output):
            return SimpleNamespace(original_task_root=root,entries=[
                ({"input":[{**tool,"arguments":json.dumps(arguments)}, output]}, None, "sha"),
            ])

        self.assertEqual(_public_operations(archive(args,observation)),[
            ({"name":"public_search","arguments":{"query":"museum"}},result,False),
        ])
        with self.assertRaisesRegex(ValueError,"outside the task public tool contract"):
            _public_operations(archive({**args,"cmd":command+" | head -c 100"},observation))
        with self.assertRaises(ValueError):
            _public_operations(archive(args,{**observation,"output":"Output:\n{"}))

    def test_sealed_deepsearch_replay_rejects_undeclared_work(self):
        reply = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
            {"function": {"name": "exec", "arguments":
                          '{"command":"python /workspace/environment/tool.py --describe other_tool"}'}}
        ]}}]}
        with self.assertRaisesRegex(ValueError, "undeclared public retrieval"):
            _sealed_operations([("id", {}, reply, 0, 0, "checksum")], {"messages": []})

    def test_offline_judge_usage_allows_only_missing_optional_null_counters(self):
        usage = {"completion_tokens": 224, "prompt_tokens_details": {"cached_tokens": 640}}
        archived = {**usage, "prompt_tokens_details": {
            **usage["prompt_tokens_details"], "image_tokens": None, "text_tokens": None
        }}
        self.assertTrue(_same_judge_usage(archived, usage))
        self.assertTrue(_same_judge_usage(usage, archived))
        self.assertFalse(_same_judge_usage(archived, {**usage, "completion_tokens": 225}))
        self.assertFalse(_same_judge_usage(archived, {**usage, "prompt_tokens_details": {
            **archived["prompt_tokens_details"], "image_tokens": 1
        }}))

    def test_public_reader_accepts_only_this_episodes_result_urls(self):
        task = SimpleNamespace(task_id="museum")
        tools = PublicSearchTools(task)
        hit = {"url": "https://example.org/museum", "snippet": "Museum opened in 1970"}
        args = {"name": "read_result", "arguments": {"url": hit["url"]}}
        reader = Mock(return_value={"content": "museum"})
        with (
            patch("trustrsi.integrations.flashrsi.runtime.public_search.search_results", return_value=[hit]),
            patch.dict(
                sys.modules,
                {"flashrsi.integrations._browsecomp_web": SimpleNamespace(read=reader)},
            ),
        ):
            self.assertIn("error", tools.call(args))
            reader.assert_not_called()
            tools.call({"name": "public_search", "arguments": {"query": "museum opening"}})
            self.assertEqual(tools.call(args), {"content": "museum"})
            self.assertIn("error", PublicSearchTools(task).call(args))
            reader.assert_called_once()

    def test_private_gold_and_explicit_judge_profile_checked_before_inference(self):
        for name in ("widesearch", "deepsearchqa"):
            task = SimpleNamespace(task_id="develop", env=name)
            bench = SimpleNamespace(
                name=name, config={}, _tasks_by_id={"develop": task}, _rows_by_id={"develop": {}}
            )
            binding = WebResearchEnvironment(SimpleNamespace(native_benchmarks=[bench], config={}, directory="."))
            with self.assertRaises(ValueError):
                binding.prepare([task])

    def test_tool_reminder_is_explicit_and_scoped_to_supported_runner(self):
        self.assertNotIn("_trust_tool_contract_reminder", target_config("hermes", "agent", {}))
        self.assertTrue(
            target_config("hermes", "agent", {}, {"tool_contract_reminder": True})[
                "_trust_tool_contract_reminder"
            ]
        )
        with self.assertRaises(ValueError):
            target_config("miniagent", "agent", {}, {"tool_contract_reminder": True})

    def test_claude_scratch_shell_must_be_explicit(self):
        plain = target_config("claude_code", "agent", {})
        self.assertNotIn("Bash", plain["tools"])
        scratch = target_config("claude_code", "agent", {}, {"scratch_shell": True})
        self.assertIn("Bash", scratch["tools"])
        self.assertIn("Bash", scratch["allowed_tools"])
        with self.assertRaises(ValueError):
            target_config("hermes", "agent", {}, {"scratch_shell": True})
