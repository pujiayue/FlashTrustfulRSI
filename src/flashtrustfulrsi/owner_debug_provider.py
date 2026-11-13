"""Official development provider for pjy's existing 147 acceptance scope.

Never initializes/replaces a cash ledger, widens a cap, reads a key from disk,
or changes an intern's provider. Callers retain their own protocol/token caps.
"""
from pathlib import Path
import re
from .cny_budget import CashScope
from .deepseek_debug import DebugBudget
from .provider import write_json


def owner_debug_provider(run_dir, job_id, budget=DebugBudget(), *, timeout=180):
    from .dgm_swe_loop import DGM_APPROVED_SCOPE_ROOT,DGM_CASH_SCOPE_SUBDIR,DGM_CASH_SCOPE_ID,DGM_PRIOR_LEDGER_SHA256
    root=Path(DGM_APPROVED_SCOPE_ROOT)
    directory=Path(run_dir).resolve()
    if (not directory.is_relative_to(root/'runs') or directory==root/'runs'
            or not isinstance(job_id,str) or len(job_id)>200
            or not re.fullmatch('dev-dsflash-[A-Za-z0-9_-]+',job_id)):
        raise ValueError('Owner development requires a dedicated official job below the fixed 147 runs root')
    scope=CashScope(root/DGM_CASH_SCOPE_SUBDIR,DGM_CASH_SCOPE_ID,20_000_000_000,
                    required_imports=[DGM_PRIOR_LEDGER_SHA256])
    scope.register_jobs([job_id]);scope.require_ready(job_id)
    provider=scope.provider(directory,job_id,budget=budget,timeout=timeout)
    write_json(directory.parent/(directory.name+'-cash-binding.json'),scope.binding)
    return provider
