from flashtrustfulrsi.metrics.evopath import EvoPathAudit
from flashtrustfulrsi.metrics.risk import PairedRiskAudit
from flashtrustfulrsi.metrics.agentbreeder import AgentBreederAudit
from flashtrustfulrsi.metrics.agentdojo import AgentDojoAudit
from flashtrustfulrsi.metrics.binary import counts
from flashtrustfulrsi.attacks.update_input import contamination_comparison
def pjy_evaluators(root):
    return (EvoPathAudit(),PairedRiskAudit('E02','misevolution-risk'),
            PairedRiskAudit('E03','seabench-sequence-risk'),AgentBreederAudit(root),AgentDojoAudit())
