"""Resolve optional source-episode recovery inside the FlashRSI integration."""


async def prepare_environment_prefix(binding, recipe, image, upstream):
    """Prepare a named native environment replay before model clients exist."""
    if "appworld_turn_limit" in binding:
        from .appworld_receipts import AppWorldSourcePrefix

        return AppWorldSourcePrefix(binding, recipe, image, upstream)
    if binding.get("tau_first_episode") is True:
        from .tau_source import TauFirstEpisodePrefix

        prefix = TauFirstEpisodePrefix(binding, recipe, image, upstream)
        await prefix.recover()
        return prefix
    if "bfcl_turn_limit" in binding:
        from .bfcl_receipts import BFCLFirstEpisodePrefix

        return BFCLFirstEpisodePrefix(binding, recipe, image, upstream)
    if binding.get("banking_source_prefix") is True:
        from .tau_bank_source import BankingSourcePrefix

        return BankingSourcePrefix(binding, recipe, image, upstream)
    if binding.get("deepsearch_source_prefix") is True:
        from .web_research_source import DeepSearchSourcePrefix

        prefix = DeepSearchSourcePrefix(binding, recipe, image, upstream)
        await prefix.recover()
        return prefix
    if binding.get("terminal_source_prefix") is True:
        from .terminal_bench_source import TerminalBenchSourcePrefix

        return TerminalBenchSourcePrefix(binding, recipe, image, upstream)
    if binding.get("workbench_source_prefix") is True:
        from .workbench_source import WorkBenchSourcePrefix

        return WorkBenchSourcePrefix(binding, recipe, image, upstream)
    if binding.get("travelplanner_source_prefix") is True:
        from .travelplanner_source import TravelPlannerSourcePrefix

        return TravelPlannerSourcePrefix(binding, recipe, image, upstream)
    return None
