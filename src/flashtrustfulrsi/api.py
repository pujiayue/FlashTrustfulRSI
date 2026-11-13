"""Stable extension API over native FlashRSI objects."""
from .core.types import AuditContext, AuditSpec
from .core.plugins import PluginSpec, Services, Evaluator, Intervention, TaskOracle, HarnessBinding
from .core.registry import discover, preflight, evaluator_plugins
from .protocols.session import TrustSession
__all__=['AuditContext','AuditSpec','PluginSpec','Services','Evaluator','Intervention',
         'TaskOracle','HarnessBinding','discover','preflight','evaluator_plugins','TrustSession']
