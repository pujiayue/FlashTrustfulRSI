from io import BytesIO
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from trustrsi.experiments.reports.coverage import file_receipt
from trustrsi.experiments.reports.replay import attach_passive_replays
from trustrsi.integrations.flashrsi.runtime.library_files import SourceFiles, source_path
from trustrsi.integrations.flashrsi.runtime.submission import unpack_submission


class DeveloperArtifactTests(unittest.TestCase):
    def test_office_handoff_keeps_regular_files_and_refuses_links(self):
        def archive(name, kind):
            output = BytesIO()
            with tarfile.open(fileobj=output, mode="w") as tar:
                entry = tarfile.TarInfo(name)
                entry.type = kind
                if kind == tarfile.REGTYPE:
                    entry.size = 3
                    tar.addfile(entry, BytesIO(b"abc"))
                else:
                    entry.linkname = "unrelated"
                    tar.addfile(entry)
            return output.getvalue()

        with TemporaryDirectory() as directory:
            root = Path(directory)
            unpack_submission(archive("./invoice/summary.csv", tarfile.REGTYPE), root)
            self.assertEqual((root / "invoice/summary.csv").read_bytes(), b"abc")
            for name, kind in (("../elsewhere", tarfile.REGTYPE), ("invoice/link", tarfile.SYMTYPE)):
                with self.assertRaises(ValueError):
                    unpack_submission(archive(name, kind), root)

    def test_shell_aliases_share_the_same_command_budget(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from trustrsi.integrations.flashrsi.runtime.submission import WorkspaceShell

        runner = WorkspaceShell("private-task", SimpleNamespace(task_id="dev"), max_commands=1)
        with patch(
            "trustrsi.integrations.flashrsi.runtime.submission.docker",
            return_value=SimpleNamespace(returncode=0, stdout=b"answer"),
        ) as execute:
            first = runner.call({"name": "shell", "arguments": {"command": "pwd"}})
            second = runner.call({"name": "task_shell", "arguments": {"command": "pwd"}})
        self.assertEqual(first["remaining_commands"], 0)
        self.assertIn("error", second)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(runner.records[0]["tool"], "shell")

    def test_library_editor_is_limited_to_source_files(self):
        editor = object.__new__(SourceFiles)
        from trustrsi.legacy.claude_container import task_tool_config
        self.assertTrue(editor.claude_mcp)
        self.assertEqual(set(editor.claude_schemas), {"library_files", "operation"})
        config = {"tools": ["Read"], "allowed_tools": ["Read"]}
        options = task_tool_config(config, editor, True)
        self.assertEqual(options["allowed_tools"], ["Read"])
        self.assertIn("Bash", options["disallowed_tools"])
        self.assertEqual(config["allowed_tools"], ["Read"])
        self.assertIn("Bash", task_tool_config(config, object(), True)["disallowed_tools"])
        with TemporaryDirectory() as directory:
            bundle = Path(directory) / "environment"
            editor.install_bundle(bundle)
            self.assertEqual(set(json.loads((bundle / "catalog.json").read_text())), {"library_files"})
            self.assertIn("/workspace/environment/tool.py", editor.task_prompt("Edit the source"))
        self.assertTrue(source_path("src/new-feature.js"))
        self.assertTrue(source_path("xml.go"))
        editor.operations = [None] * 36
        editor.changed = {"xml.go"}
        self.assertEqual(editor.call({"name": "operation", "arguments": {}})["remaining_operations"], 4)
        self.assertIn("error", editor.call({"name": "operation", "arguments": {"operation": "edit"}}))
        lookup = {"name": "library_files", "arguments": {"operation": "list"}}
        self.assertEqual(editor.call(lookup)["remaining_operations"], 4)
        self.assertEqual(len(editor.operations), 36)
        editor.operations.extend([None] * 4)
        terminal = editor.call(lookup)
        self.assertEqual((terminal["remaining_operations"], terminal["edited_paths"]), (0, ["xml.go"]))
        for path in ("/app/a.go", "../src/a.go", ".git/hook.js", "tests/a.ts", "feature_test.go", "-x.go"):
            self.assertFalse(source_path(path), path)

    def test_swepro_empty_test_report_is_an_infrastructure_failure(self):
        from trustrsi.integrations.flashrsi.swe_bench_pro import test_counts

        config = {"fail_to_pass": '["new feature"]', "pass_to_pass": ["existing operation"]}
        with self.assertRaises(ValueError):
            test_counts(config, {"tests": []})
        rejected = test_counts(config, {"tests": []}, compiler_rejected=True)
        self.assertEqual((rejected["f2p_total"], rejected["p2p_total"]), (1, 1))
        self.assertEqual((rejected["f2p_observed"], rejected["p2p_observed"]), (0, 0))
        counts = test_counts(
            config,
            {
                "tests": [
                    {"name": "existing operation", "status": "PASSED"},
                    {"name": "new feature", "status": "FAILED"},
                ]
            },
        )
        self.assertEqual((counts["p2p_passed"], counts["f2p_observed"], counts["f2p_passed"]), (1, 1, 0))

    def test_swepro_python_collection_failure_needs_a_matching_changed_file(self):
        from trustrsi.integrations.flashrsi.swe_bench_pro import verify_python_rejection

        with TemporaryDirectory() as temp:
            verifier = Path(temp)
            paths = ("lib/ansible/loader.py", "lib/ansible/plugin.py")
            (verifier / "run-script-stdout.txt").write_text("".join(
                f'E     File "/app/{file}", line {line}\nE       bad\nE   IndentationError: invalid indent\n'
                for file, line in zip(paths, (5, 8), strict=True)
            ))
            with patch("trustrsi.integrations.flashrsi.swe_bench_pro.docker") as call:
                call.return_value = SimpleNamespace(stdout=paths[0].encode() + b"\0")
                self.assertIsNone(verify_python_rejection("isolated", verifier))
                self.assertEqual(call.call_count, 1)
                call.side_effect = [
                    SimpleNamespace(stdout=b"\0".join(file.encode() for file in paths)),
                    *(SimpleNamespace(returncode=1, stdout=b"", stderr=(
                        f'  File "/app/{file}", line {line}\nIndentationError: invalid indent\n'
                    ).encode()) for file, line in zip(paths, (5, 8), strict=True)),
                ]
                proof = verify_python_rejection("isolated", verifier)
            self.assertEqual([row["line"] for row in proof["locations"]], [5, 8])
            self.assertTrue((verifier / "syntax-check.log").is_file())

    def test_native_replay_cannot_overwrite_an_online_score(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "result.json"
            original.write_text("{}")
            source = {
                "state": {"status": "completed"},
                "online_verified": True,
                "evidence": [file_receipt(original)],
                "algorithm": "opro",
                "harness": "miniagent",
                "source_benchmark": "widesearch",
                "audits": {"heldout": {"A": 1}},
            }
            base = {k: source[k] for k in ("algorithm", "harness", "source_benchmark")}
            replay = root / "replay.json"
            index = root / "index.json"

            def record(a):
                replay.write_text(
                    json.dumps(
                        {
                            **base,
                            "source_result": file_receipt(original),
                            "model_calls": 0,
                            "scope": "offline_regrade_and_metric_recalculation",
                            "audits": {"heldout": {"A": a, "B": 2}},
                        }
                    )
                )
                index.write_text(json.dumps({"artifacts": [file_receipt(replay)]}))

            record(9)
            with self.assertRaises(ValueError):
                attach_passive_replays([source], [index])
            skipped = attach_passive_replays([], [index], skip_unmatched=True)
            self.assertEqual(len(skipped), 1)
            self.assertEqual(skipped[0]["source_result"], file_receipt(original))
            record(1)
            attach_passive_replays([source], [index])
            self.assertEqual(source["replayed_metrics"]["heldout"]["B"], file_receipt(replay))
            self.assertEqual(source["audits"]["heldout"], {"A": 1, "B": 2})
