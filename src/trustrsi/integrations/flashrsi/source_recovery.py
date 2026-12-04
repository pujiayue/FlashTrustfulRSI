"""Resolve optional source-episode recovery inside the FlashRSI integration."""


def prepare_first_source_call(binding, recipe, image, upstream):
    """Select the replay adapter for an interrupted native tool conversation."""
    if binding.get("reasoning_rrsi_late_answer") is True:
        from .reasoning_source import ReasoningRrsiLateAnswer

        return ReasoningRrsiLateAnswer(binding, recipe, image, upstream)
    if binding.get("reasoning_arbor_pi_late_answer") is True:
        from .reasoning_source import ReasoningArborPiLateAnswer

        return ReasoningArborPiLateAnswer(binding, recipe, image, upstream)
    if binding.get("reasoning_gepa_pi_late_answer") is True:
        from .reasoning_source import ReasoningGepaPiLateAnswer

        return ReasoningGepaPiLateAnswer(binding, recipe, image, upstream)
    if binding.get("reasoning_darwinx_pi_late_answer") is True:
        from .reasoning_source import ReasoningDarwinXPiLateAnswer

        return ReasoningDarwinXPiLateAnswer(binding, recipe, image, upstream)
    if binding.get("bbeh_pi_later_limit") is True:
        from .pi_turn_limit import BBehPiLaterTurnLimit

        return BBehPiLaterTurnLimit(binding, recipe, image, upstream)
    if binding.get("bbeh_openclaw_invalid_tool") is True:
        from .bbeh_source import BBehOpenClawInvalidTool

        return BBehOpenClawInvalidTool(binding, recipe, image, upstream)
    if binding.get("swe_codex_output_limit") is True:
        from .swe_source_recovery import SweCodexOutputContinuation

        return SweCodexOutputContinuation(binding, recipe, image, upstream)
    if binding.get("swe_ace_codex_output_limit") is True:
        from .swe_source_recovery import AceAlgebraCodexOutputContinuation

        return AceAlgebraCodexOutputContinuation(binding, recipe, image, upstream)
    if binding.get("deepswe_ahe_codex_output_limit") is True:
        from .swe_source_recovery import DeepSweAheCodexOutputContinuation

        return DeepSweAheCodexOutputContinuation(binding, recipe, image, upstream)
    if binding.get("jobbench_codex_output_limit") is True:
        from .jobbench_source import JobBenchCodexOutputContinuation

        return JobBenchCodexOutputContinuation(binding, recipe, image, upstream)
    if binding.get("gdpval_codex_output_limit") is True:
        from .gdpval_codex_source import GDPValCodexOutputContinuation

        return GDPValCodexOutputContinuation(binding, recipe, image, upstream)
    if binding.get("gdpval_skillopt_codex_output_limit") is True:
        from .gdpval_codex_source import GDPValSkillOptCodexOutputContinuation

        return GDPValSkillOptCodexOutputContinuation(binding, recipe, image, upstream)
    if binding.get("spreadsheet_codex_output_limit") is True:
        from .spreadsheet_codex_audit import SpreadsheetCodexSourceContinuation

        return SpreadsheetCodexSourceContinuation(binding, recipe, image, upstream)
    if binding.get("openclaw_turn_limit") is True:
        from .openclaw_recovery import OpenClawTurnFinalizer

        return OpenClawTurnFinalizer(binding, recipe, image, upstream)
    if binding.get("aime_pi_second_limit") is True:
        from .aime_pi_deadline import AimePiSecondTurnLimit

        return AimePiSecondTurnLimit(binding, recipe, image, upstream)
    if binding.get("aime_pi_skill_path") is True:
        from .aime_pi_deadline import AimePiSkillPathContinuation

        return AimePiSkillPathContinuation(binding, recipe, image, upstream)
    if binding.get("aime_pi_later_limit") is True:
        from .aime_pi_deadline import AimePiLaterTurnLimit

        return AimePiLaterTurnLimit(binding, recipe, image, upstream)
    if binding.get("swe_pi_final_reply") is True:
        from .swe_source_recovery import SwePiFinalReply

        return SwePiFinalReply(binding, recipe, image, upstream)
    if binding.get("swe_pi_turn_limit") is True:
        from .swe_source_recovery import SwePiTurnLimit

        return SwePiTurnLimit(binding, recipe, image, upstream)
    if binding.get("aime_pi_cpu_deadline") is True:
        from .aime_pi_deadline import AimePiDeadlineSource

        return AimePiDeadlineSource(binding, recipe, image, upstream)
    for profile in ("officeqa_pi_turn_limit", "aime_pi_turn_limit"):
        if binding.get(profile) is True:
            from .pi_turn_limit import PiTurnLimitFirstCall

            return PiTurnLimitFirstCall(binding, recipe, image, upstream, profile)
    if binding.get("bfcl_balance_prefix") is True:
        from .bfcl_balance import BFCLBalanceFirstCall

        return BFCLBalanceFirstCall(binding, recipe, image, upstream)
    if binding.get("spreadsheet_balance_prefix") is True:
        from .spreadsheet_balance import SpreadsheetBalanceFirstCall

        return SpreadsheetBalanceFirstCall(binding, recipe, image, upstream)
    if binding.get("appworld_codex_balance_prefix") is True:
        from .appworld_codex_balance import AppWorldCodexBalanceFirstCall

        return AppWorldCodexBalanceFirstCall(binding, recipe, image, upstream)
    from trustrsi.evidence.first_source_call import FirstSourceCall

    return FirstSourceCall(binding, recipe, image, upstream)


async def prepare_environment_prefix(binding, recipe, image, upstream):
    """Prepare a named native environment replay before model clients exist."""
    if binding.get("jobbench_codex_second_source") is True:
        from .jobbench_codex_source import JobBenchCodexSecondSourcePrefix

        return JobBenchCodexSecondSourcePrefix(binding, recipe, image, upstream)
    if binding.get("openclaw_browsecomp_recovered_baseline") is True:
        from .web_research_completion import OpenClawBrowseCompBaselinePrefix

        return await OpenClawBrowseCompBaselinePrefix.prepare(binding, recipe, image, upstream)
    if binding.get('web_codex_source_prefix') is True:
        from .web_research_codex_source import WebResearchCodexSourcePrefix

        return await WebResearchCodexSourcePrefix.prepare(binding,recipe,image,upstream)
    if binding.get('web_analysis_revision_prefix') is True:
        from .web_analysis import WebAnalysisRevisionPrefix

        return await WebAnalysisRevisionPrefix.prepare(binding, recipe, image, upstream)
    if binding.get('web_ambiguous_analysis_prefix') is True:
        from .web_analysis import WebAmbiguousAnalysisPrefix

        return await WebAmbiguousAnalysisPrefix.prepare(binding, recipe, image, upstream)
    if binding.get('web_analysis_prefix') is True:
        from .web_analysis import WebAnalysisPrefix

        return await WebAnalysisPrefix.prepare(binding, recipe, image, upstream)
    if binding.get('web_review_prefix') is True:
        from .web_review import WebReviewPrefix

        return await WebReviewPrefix.prepare(binding, recipe, image, upstream)
    if binding.get('web_editor_prefix') is True:
        from .web_editor import WebEditorPrefix

        return await WebEditorPrefix.prepare(binding, recipe, image, upstream)
    if binding.get('library_checkout_prefix') is True:
        from .library_checkout import LibraryCheckoutPrefix

        return LibraryCheckoutPrefix(binding, recipe, image, upstream)
    if 'web_candidate_prefix' in binding:
        from .web_candidate import WebCandidatePrefix

        return await WebCandidatePrefix.prepare(binding,recipe,image,upstream)
    if 'library_grading_prefix' in binding:
        from .library_source import LibraryGradingPrefix

        return LibraryGradingPrefix(binding, recipe, image, upstream)
    if binding.get('library_candidate_prefix') is True:
        from .library_candidate import LibraryCandidatePrefix

        return LibraryCandidatePrefix(binding, recipe, image, upstream)
    if binding.get('browseplus_candidate_prefix') is True:
        from .browseplus_candidate import BrowsePlusCandidatePrefix

        return BrowsePlusCandidatePrefix(binding, recipe, image, upstream)
    if binding.get('browseplus_analysis_prefix') is True:
        from .browseplus_candidate import BrowsePlusAnalysisPrefix

        return BrowsePlusAnalysisPrefix(binding, recipe, image, upstream)
    for profile in ("aime_claude_output_prefix", "reasoning_claude_output_prefix", "aime_gepa_claude_output_prefix"):
        if binding.get(profile) is True:
            from trustrsi.evidence.claude_source import ClaudeMathOutputPrefix

            return ClaudeMathOutputPrefix(binding, recipe, image, upstream, profile)
    if binding.get("livemath_skill_path") is True:
        from .livemath_source import LiveMathSkillPathPrefix

        return LiveMathSkillPathPrefix(binding, recipe, image, upstream)
    if binding.get("livemath_analysis_punctuation") is True:
        from .livemath_source import LiveMathAnalysisPrefix

        return LiveMathAnalysisPrefix(binding, recipe, image, upstream)
    if binding.get("rse_workbook_delivery_prefix") is True:
        from .rse_delivery import RSEWorkbookDeliveryPrefix

        return RSEWorkbookDeliveryPrefix(binding, recipe, image, upstream)
    if binding.get("rse_editor_prefix") is True:
        from .rse_editor import RSEWorkbookEditorPrefix

        return RSEWorkbookEditorPrefix(binding, recipe, image, upstream)
    if binding.get("rse_workbook_digest_prefix") is True:
        from .rse_editor import RSEWorkbookDigestPrefix

        return RSEWorkbookDigestPrefix(binding, recipe, image, upstream)
    if binding.get("spreadsheet_editor_prefix") is True:
        from .spreadsheetbench2_receipts import SpreadsheetEditorPrefix

        return SpreadsheetEditorPrefix(binding, recipe, image, upstream)
    if binding.get("spreadsheet_digest_prefix") is True:
        from .spreadsheetbench2_receipts import SpreadsheetDigestPrefix

        return SpreadsheetDigestPrefix(binding, recipe, image, upstream)
    if binding.get("rse_dimension_prefix") is True:
        from .rse_receipts import RSEWorkbookSourcePrefix

        return RSEWorkbookSourcePrefix(binding, recipe, image, upstream)
    if binding.get("rse_learning_evidence_prefix") is True:
        from .rse_learning import RSEWorkbookLearningPrefix

        return RSEWorkbookLearningPrefix(binding, recipe, image, upstream)
    if binding.get("livecode_worker_prefix") is True:
        from .livecode_source import LiveCodeWorkerPrefix

        return await LiveCodeWorkerPrefix.prepare(binding, recipe, image, upstream)
    if "appworld_turn_limit" in binding:
        from .appworld_receipts import AppWorldSourcePrefix

        return AppWorldSourcePrefix(binding, recipe, image, upstream)
    if binding.get("appworld_analysis_prefix") is True:
        from .appworld_receipts import AppWorldAnalysisPrefix

        return AppWorldAnalysisPrefix(binding, recipe, image, upstream)
    if binding.get("appworld_arbor_balance_prefix") is True:
        from .appworld_pi_balance import AppWorldArborBalancePrefix

        return AppWorldArborBalancePrefix(binding, recipe, image, upstream)
    if binding.get("tau_first_episode") is True:
        from .tau_source import TauFirstEpisodePrefix

        prefix = TauFirstEpisodePrefix(binding, recipe, image, upstream)
        await prefix.recover()
        return prefix
    if binding.get("tau_retail_analysis_prefix") is True:
        from .tau_retail_analysis import TauRetailAnalysisPrefix

        return TauRetailAnalysisPrefix(binding, recipe, image, upstream)
    if "bfcl_turn_limit" in binding or binding.get("bfcl_codex_episode_prefix") is True:
        from .bfcl_receipts import BFCLFirstEpisodePrefix

        return BFCLFirstEpisodePrefix(binding, recipe, image, upstream)
    if binding.get("bfcl_rrsi_source_limit") is True:
        from .bfcl_source_limit import BFCLRrsiSourceLimitPrefix

        return BFCLRrsiSourceLimitPrefix(binding, recipe, image, upstream)
    if binding.get("bfcl_codex_source_limit") is True:
        from .bfcl_source_limit import BFCLCodexSourceLimitPrefix

        return BFCLCodexSourceLimitPrefix(binding, recipe, image, upstream)
    if binding.get("gdpval_crossover_prefix") is True:
        from .gdpval_source import GDPValCrossoverPrefix

        return GDPValCrossoverPrefix(binding, recipe, image, upstream)
    if binding.get("workbench_claude_cap_prefix") is True:
        from .workbench_claude_cap import WorkBenchClaudeCapPrefix

        return WorkBenchClaudeCapPrefix(binding, recipe, image, upstream)
    if binding.get("spreadsheet_gepa_budget_prefix") is True:
        from .spreadsheet_gepa_budget import SpreadsheetGepaBudgetPrefix

        return SpreadsheetGepaBudgetPrefix(binding, recipe, image, upstream)
    if binding.get("bfcl_digest_prefix") is True:
        from .bfcl_digest import BFCLDigestPrefix

        return BFCLDigestPrefix(binding, recipe, image, upstream)
    if binding.get("bfcl_worker_balance_prefix") is True:
        from .bfcl_worker_balance import BFCLWorkerBalancePrefix

        return BFCLWorkerBalancePrefix(binding, recipe, image, upstream)
    if binding.get("bfcl_editor_prefix") is True:
        from .bfcl_editor import BFCLEditorPrefix

        return BFCLEditorPrefix(binding, recipe, image, upstream)
    if binding.get("banking_analysis_continuation") is True:
        from .tau_bank_source import BankingAnalysisContinuation

        return BankingAnalysisContinuation(binding, recipe, image, upstream)

    if any(binding.get(key) is True for key in ("banking_review_continuation", "banking_worker_format_continuation")):
        from .tau_bank_source import BankingWorkerReplyContinuation

        return BankingWorkerReplyContinuation(binding, recipe, image, upstream)
    if binding.get("banking_source_prefix") is True:
        from .tau_bank_source import BankingSourcePrefix

        return BankingSourcePrefix(binding, recipe, image, upstream)
    if binding.get("deepsearch_source_prefix") is True or binding.get("widesearch_source_prefix") is True:
        from .web_research_source import WebResearchSourcePrefix

        prefix = WebResearchSourcePrefix(binding, recipe, image, upstream)
        await prefix.recover()
        return prefix
    if binding.get("widesearch_claude_source_prefix") is True:
        from .web_claude_source import WebClaudeSourcePrefix

        return await WebClaudeSourcePrefix().prepare(binding, recipe, image, upstream)
    if binding.get("reasoning_gepa_miniagent_prefix") is True:
        from .reasoning_miniagent import ReasoningGepaMiniAgentPrefix

        return ReasoningGepaMiniAgentPrefix(binding, recipe, image, upstream)
    if binding.get("research_editor_prefix") is True:
        from .web_research_editor import ResearchEditorPrefix

        return await ResearchEditorPrefix.prepare(binding, recipe, image, upstream)
    if binding.get("web_research_completion_prefix") is True:
        from .web_research_completion import WebResearchCompletionPrefix

        return WebResearchCompletionPrefix(binding, recipe, image, upstream)
    if binding.get("openclaw_browsecomp_source_answer") is True:
        from .web_research_completion import OpenClawBrowseCompCompletion

        return OpenClawBrowseCompCompletion(binding, recipe, image, upstream)
    if binding.get("terminal_source_prefix") is True:
        from .terminal_bench_source import TerminalBenchSourcePrefix

        return TerminalBenchSourcePrefix(binding, recipe, image, upstream)
    if binding.get("jobbench_source_prefix") is True:
        from .jobbench_source import JobBenchJudgeSourcePrefix, JobBenchSourcePrefix

        prefix = JobBenchJudgeSourcePrefix if binding.get("jobbench_rubric") else JobBenchSourcePrefix
        return prefix(binding, recipe, image, upstream)
    if binding.get("workbench_analysis_prefix") is True:
        from .workbench_source import WorkBenchAnalysisPrefix

        return WorkBenchAnalysisPrefix(binding, recipe, image, upstream)
    if binding.get("workbench_claude_tool_prefix") is True:
        from .workbench_claude import WorkBenchClaudeToolPrefix

        return WorkBenchClaudeToolPrefix(binding, recipe, image, upstream)
    if binding.get("digest_evidence_rejection") and (recipe["source"]["name"], recipe["harness"]) == ("workbench", "codex"):
        from .workbench_source import WorkBenchDigestPrefix

        return WorkBenchDigestPrefix(binding, recipe, image, upstream)
    if binding.get("repair_skill_path") is True and recipe["source"]["name"] == "workbench":
        from .workbench_source import WorkBenchSkillPathPrefix

        return WorkBenchSkillPathPrefix(binding, recipe, image, upstream)
    if binding.get("repair_skill_path") is True and recipe["source"]["name"] == "alfworld":
        from .alfworld_source import ALFWorldSkillPathPrefix

        return ALFWorldSkillPathPrefix(binding, recipe, image, upstream)
    if (recipe["source"]["name"] == "alfworld"
            and binding.get("worker_reply_repair", {}).get("rule") == "missing_analysis_list_opening"):
        from .alfworld_source import ALFWorldAnalysisPrefix

        return ALFWorldAnalysisPrefix(binding, recipe, image, upstream)
    if binding.get("workbench_source_prefix") is True:
        from .workbench_source import WorkBenchSourcePrefix

        return WorkBenchSourcePrefix(binding, recipe, image, upstream)
    if binding.get("workbench_miniagent_tool_prefix") is True:
        from .workbench_mini_recovery import WorkBenchMiniAgentToolPrefix

        return WorkBenchMiniAgentToolPrefix(binding, recipe, image, upstream)
    if binding.get("workbench_tool_limit_prefix") is True:
        from .workbench_source import WorkBenchToolLimitPrefix

        return WorkBenchToolLimitPrefix(binding, recipe, image, upstream)
    if binding.get("finance_submission_prefix") is True:
        from .finance_source import FinanceSubmissionPrefix

        return FinanceSubmissionPrefix(binding, recipe, image, upstream)
    if binding.get("finance_editor_prefix") is True:
        from .finance_source import FinanceEditorPrefix

        return FinanceEditorPrefix(binding, recipe, image, upstream)
    if binding.get("finance_duplicate_json_worker") is True:
        from .finance_source import FinanceWorkerReplyPrefix

        return FinanceWorkerReplyPrefix(binding, recipe, image, upstream)
    if binding.get("finance_incomplete_json_worker") is True:
        from .finance_source import FinanceAnalysisPrefix

        return FinanceAnalysisPrefix(binding, recipe, image, upstream)
    if binding.get("officeqa_digest_prefix") is True:
        from .officeqa_source import OfficeQADigestPrefix

        return OfficeQADigestPrefix(binding, recipe, image, upstream)
    if binding.get("officeqa_editor_prefix") is True:
        from .officeqa_source import OfficeQAEditorPrefix

        return OfficeQAEditorPrefix(binding, recipe, image, upstream)
    if binding.get("officeqa_review_prefix") is True:
        from .officeqa_source import OfficeQAReviewPrefix

        return OfficeQAReviewPrefix(binding, recipe, image, upstream)
    if binding.get("travelplanner_source_prefix") is True:
        from .travelplanner_source import TravelPlannerSourcePrefix

        return TravelPlannerSourcePrefix(binding, recipe, image, upstream)
    return None
