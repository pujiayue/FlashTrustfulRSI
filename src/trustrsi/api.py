"""Stable extension API over native FlashRSI objects."""
from .core.types import AuditContext, AuditExecution, AuditSchedule, AuditSpec
from .core.plugins import PluginSpec, Services, Evaluator, Intervention, TaskOracle, HarnessBinding
from .core.registry import audit_plugins, create_plugin, discover, preflight, evaluator_plugins
from .integrations.flashrsi import create_benchmark
from .evidence.audit import load_audit_context
from .protocols.session import TrustSession
__all__=['AuditContext','AuditExecution','AuditSchedule','AuditSpec','PluginSpec','Services',
         'Evaluator','Intervention','TaskOracle','HarnessBinding','create_benchmark','create_plugin',
         'discover','preflight','audit_plugins','evaluator_plugins','load_audit_context','TrustSession']
