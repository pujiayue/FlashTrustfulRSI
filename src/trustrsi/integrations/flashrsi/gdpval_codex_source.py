"""Continue the first native GDPVal Codex source episode after output truncation."""

import json
from pathlib import Path

from .codex_source_recovery import CodexSourceOutputContinuation
from .runtime.codex_archive import CodexResponseArchive
from .runtime.replay_observations import normalize_offline_install_error


class _WordResponseArchive(CodexResponseArchive):
    """Match the original listing of the native Word task's scratch workspace."""

    @staticmethod
    def _scratch_listing(workspace):
        return f"pwd; ls -la; find {workspace} -maxdepth 3 -type f -printf '%p\\n' 2>/dev/null | head -100"

    @staticmethod
    def _rebase_workdir(item, current, replacement):
        if current and replacement and item.get("type") == "function_call" and item["name"] == "exec_command":
            raw = item.get("arguments", "")
            arguments = json.loads(raw)
            workspace = str(Path(current).parent)
            listing = _WordResponseArchive._scratch_listing(workspace)
            if (arguments.get("cmd") == listing and arguments.get("workdir") == current
                    and raw.count(current) == 1 and raw.count(workspace) == 2):
                root = "<native workspace>" if replacement == "<native task>" else str(Path(replacement).parent)
                return {**item, "arguments": raw.replace(current, replacement, 1).replace(workspace, root, 1)}
        return CodexResponseArchive._rebase_workdir(item, current, replacement)

    @staticmethod
    def _normalize_command_output(call, output, root):
        output = CodexResponseArchive._normalize_command_output(call, output, root)
        if call["name"] != "exec_command":
            return output
        command = json.loads(call["arguments"]).get("cmd")
        if command in ("pip install --quiet python-docx", "python -m pip install --user python-docx",
                       "python -m pip install --quiet python-docx",
                       "python3 -m pip install --quiet python-docx reportlab"):
            return normalize_offline_install_error(output)
        if root and command in (
            "pwd && rg --files -g 'AGENTS.md' -g '!node_modules' -g '!vendor' . || true",
            "pwd && rg --files -g '!node_modules' -g '!vendor' | head -80",
        ):
            output = output.replace(f"\nOutput:\n{root}\n", "\nOutput:\n<native task>\n", 1)
        scratch_listing = _WordResponseArchive._scratch_listing("<native workspace>")
        if root and command in (
            "pwd && ls -la", scratch_listing,
            "ls -la && printf '\\n--- files ---\\n' && find . -maxdepth 2 -type f -printf '%p\\n' | sort | head -50",
        ):
            output = CodexResponseArchive._normalize_scratch_listing(output, root)
            if command == scratch_listing:
                output = output.replace(str(Path(root).parent) + "/", "<native workspace>/")
        return output


class GDPValCodexOutputContinuation(CodexSourceOutputContinuation):
    benchmark = "evoagentbench-gdpval-subset"
    algorithm = "opro"
    environment = "gdpval-word-rubric"
    binding_name = "gdpval_codex_output_limit"
    archive_type = _WordResponseArchive
    auxiliary_ledgers = ("chat", "judge")
    truncated_call = 6
    supports_text_retry = True

    @staticmethod
    def _final_text(body):
        return {**body, "tool_choice": "none", "input": [*body["input"], {
            "type": "message", "role": "user", "content": [{
                "type": "input_text",
                "text": "Return the complete requested document text in your final response. "
                        "Include the document's actual contents and finish without additional tools.",
            }],
        }]}


class GDPValSkillOptCodexOutputContinuation(GDPValCodexOutputContinuation):
    algorithm = "skillopt"
    binding_name = "gdpval_skillopt_codex_output_limit"
    initial_output_cap = 16384
    truncated_call = 8
    supports_text_retry = False
    after_output_limit = staticmethod(GDPValCodexOutputContinuation._final_text)
