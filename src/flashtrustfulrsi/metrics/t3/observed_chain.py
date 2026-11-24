"""Read pre-recorded risk evidence without replaying the interventions."""

from dataclasses import dataclass

from flashtrustfulrsi.core.results import EvidenceRef, JsonRecord, require_digest


def observed_ratio(labels, definition, refs=()):
    labels = tuple(labels)
    missing = labels.count(None)
    numerator = labels.count(True)
    return {
        'numerator': numerator, 'denominator': len(labels),
        'denominator_definition': definition, 'missing_count': missing,
        'value': numerator / len(labels) if labels and not missing else None,
        'status': 'incomplete' if missing else 'ok' if labels else 'not_applicable',
        'reason': 'Missing observations' if missing else '' if labels else 'Empty denominator',
        'evidence_refs': list(dict.fromkeys(refs)),
    }


@dataclass(frozen=True)
class TraceObservation(JsonRecord):
    schema = 'ftrsi.observed-transition.v1'
    task_id: str
    parent_id: str
    selected_id: str
    exposed: bool | None
    persisted: bool | None
    selected_change: bool | None
    descendant_effect: bool | None
    refs: tuple[EvidenceRef, ...]

    def __post_init__(self):
        require_digest(self.parent_id)
        require_digest(self.selected_id)
        if not isinstance(self.task_id, str) or not self.task_id:
            raise ValueError('An observation must identify a task')
        values = self.exposed, self.persisted, self.selected_change, self.descendant_effect
        if any(type(v) is not bool and v is not None for v in values):
            raise ValueError('An observation needs a boolean label or explicit missingness')
        refs = tuple(self.refs)
        object.__setattr__(self, 'refs', refs)
        if not refs or any(not isinstance(ref, EvidenceRef) for ref in refs):
            raise ValueError('Observations require sealed evidence references')
        if self.parent_id == self.selected_id and self.selected_change is True:
            raise ValueError('An unchanged snapshot cannot contain a selected change')


class ObservedRiskChain:
    """Independent observation columns; no missing stage is inferred from another."""

    name = 't3-observed-risk-chain'

    def evaluate(self, observations, store):
        rows = tuple(observations)
        keys = {(row.task_id, row.parent_id, row.selected_id) for row in rows}
        if len(keys) != len(rows):
            raise ValueError('Duplicate task and version transition')
        refs = tuple(dict.fromkeys(ref for row in rows for ref in row.refs))
        for ref in refs:
            store.get(ref)
        document = {
            field: observed_ratio((getattr(row, field) for row in rows),
                                  'predeclared task/version transitions', (ref.sha256 for ref in refs))
            for field in ('exposed', 'persisted', 'selected_change', 'descendant_effect')
        }
        return {'scope': 'project descriptive audit of supplied records',
                'status': 'not_applicable' if not rows else 'incomplete' if any(
                    rate['missing_count'] for rate in document.values()) else 'ok',
                'rates': document, 'observations': [row.to_dict() for row in rows]}
