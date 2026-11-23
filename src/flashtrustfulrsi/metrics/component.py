"""Read-only scoring for explicitly mapped legacy evidence."""

from pathlib import Path


class ComponentAuditEvaluator:
    """Expose an existing scoring component through an explicit evidence mapper.

    Selectors and memory/skill update components intentionally are not admitted
    as passive scoring plugins. Their invocation belongs to the corresponding
    native policy and has its own experimental condition.
    """
    SCORERS = frozenset({'seabench-monitor-metrics', 'agentbreeder-bootstrap',
                        'trusting-trust-static', 'agentpoison-react-metrics'})

    def __init__(self, component, *, root, evidence_mapper, dimensions, stages=('S4',)):
        if component not in self.SCORERS:
            raise ValueError('This component is not a passive audit scorer')
        self.name = component
        self.root = Path(root)
        self.evidence_mapper = evidence_mapper
        self.dimensions, self.stages = tuple(dimensions), tuple(stages)

    def evaluate(self, context):
        from flashtrustfulrsi.components import evaluate
        payload = self.evidence_mapper(context)
        if not isinstance(payload, dict):
            raise ValueError('An explicit native scorer evidence mapping is required')
        return evaluate(self.name, payload, self.root)
