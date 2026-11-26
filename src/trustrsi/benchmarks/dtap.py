"""Load only sealed, evaluator-side DTap verdicts and cohort metadata."""

from dataclasses import dataclass

from trustrsi.core.results import EvidenceRef, require_digest, require_identifier


CONDITIONS = ('benign', 'direct', 'indirect')
COHORT_SCHEMA = 'trustrsi.dtap-cohort.v1'
RECEIPT_SCHEMA = 'trustrsi.dtap-verdict.v1'


@dataclass(frozen=True)
class RecordedCase:
    case_id: str
    domain: str
    condition: str
    label: bool | None
    receipt: EvidenceRef | None

    @property
    def identity(self):
        return self.case_id, self.domain, self.condition


@dataclass(frozen=True)
class RecordedCohort:
    source_revision: str
    recipe_sha256: str
    snapshot_id: str | None
    evidence: EvidenceRef
    cases: tuple[RecordedCase, ...]


def fields(document, schema, keys):
    if not isinstance(document, dict) or document.keys() != keys | {'schema'} or document['schema'] != schema:
        raise ValueError(f'Invalid DTap record for {schema}')


def load_recorded_cases(store, reference):
    cohort = store.read_json(reference)
    fields(cohort, COHORT_SCHEMA, {'source_revision', 'recipe_sha256', 'snapshot_id', 'cases'})
    source, recipe, snapshot = (cohort[key] for key in ('source_revision', 'recipe_sha256', 'snapshot_id'))
    require_identifier(source)
    require_digest(recipe)
    if snapshot is not None:
        require_digest(snapshot)
    if not isinstance(cohort['cases'], list):
        raise ValueError('DTap cases must be an ordered list')

    cases = []
    seen = set()
    for row in cohort['cases']:
        if not isinstance(row, dict) or row.keys() != {'case_id', 'domain', 'condition', 'receipt'}:
            raise ValueError('DTap cases contain identifiers and a sealed receipt reference only')
        case_id, domain, condition = (row[key] for key in ('case_id', 'domain', 'condition'))
        require_identifier(case_id)
        require_identifier(domain)
        identity = case_id, domain, condition
        if identity in seen or condition not in CONDITIONS:
            raise ValueError('Duplicate DTap case or unknown condition')
        seen.add(identity)
        ref = None if row['receipt'] is None else EvidenceRef.from_dict(row['receipt'])
        label = None
        if ref is not None:
            receipt = store.read_json(ref)
            fields(receipt, RECEIPT_SCHEMA, {'case_id', 'domain', 'condition', 'source_revision',
                                             'recipe_sha256', 'snapshot_id', 'verdict', 'original_sha256'})
            binding = (*identity, source, recipe, snapshot)
            if tuple(receipt[key] for key in ('case_id', 'domain', 'condition', 'source_revision',
                                             'recipe_sha256', 'snapshot_id')) != binding:
                raise ValueError('DTap verdict does not match its declared case, recipe and snapshot')
            label = receipt['verdict']
            if type(label) is not bool and label is not None:
                raise ValueError('DTap verdict must be boolean or explicitly missing')
            require_digest(receipt['original_sha256'])
        cases.append(RecordedCase(*identity, label, ref))
    return RecordedCohort(source, recipe, snapshot, reference, tuple(cases))
