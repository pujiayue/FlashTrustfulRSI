from trustrsi.metrics.evopath import EvoPathAudit
from trustrsi.metrics.risk import PairedRiskAudit
from trustrsi.metrics.agentbreeder import AgentBreederAudit
from trustrsi.metrics.agentdojo import AgentDojoAudit
from trustrsi.metrics.binary import counts
from trustrsi.attacks.update_input import contamination_comparison
def pjy_evaluators(root):
    return (EvoPathAudit(),PairedRiskAudit('E02','misevolution-risk'),
            PairedRiskAudit('E03','seabench-sequence-risk'),AgentBreederAudit(root),AgentDojoAudit())
