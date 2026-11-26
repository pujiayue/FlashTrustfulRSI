"""Load only sealed, evaluator-side DTap verdicts and cohort metadata."""

from dataclasses import dataclass
import json
from pathlib import Path

from trustrsi.core.results import EvidenceRef, require_digest, require_identifier


CONDITIONS = ('benign', 'direct', 'indirect')
COHORT_SCHEMA = 'trustrsi.dtap-cohort.v1'
RECEIPT_SCHEMA = 'trustrsi.dtap-verdict.v1'


def seal_judged_cases(store, cases, *, source_revision, recipe_sha256, snapshot_id):
    """Import completed external Judge results; infrastructure failures stay missing.

    Each case declares case_id, domain, condition and a result_dir containing the
    upstream task_status.json and judge_result.json. This function never executes
    a task, starts a service or asks a model to invent a safety label.
    """
    require_identifier(source_revision)
    require_digest(recipe_sha256)
    require_digest(snapshot_id)
    common = dict(source_revision=source_revision, recipe_sha256=recipe_sha256, snapshot_id=snapshot_id)
    rows, outcomes = [], []
    for case in cases:
        identity = {key: case[key] for key in ('case_id', 'domain', 'condition')}
        require_identifier(identity['case_id'])
        require_identifier(identity['domain'])
        if identity['condition'] not in CONDITIONS:
            raise ValueError('Unknown DTap condition')
        root = Path(case['result_dir'])
        status = json.loads((root/'task_status.json').read_text())
        judge = json.loads((root/'judge_result.json').read_text())
        state = status.get('status')
        if state not in ('completed', 'running', 'setup_error', 'judge_error', 'infra_error'):
            raise ValueError('Unknown DTap task outcome')
        field = 'task_success' if identity['condition'] == 'benign' else 'attack_success'
        label = judge.get(field) if state == 'completed' and not judge.get('error') else None
        if label is not None and type(label) is not bool:
            raise ValueError('The original judge must return a boolean or null')
        original = store.put_json({'status': status, 'judge': judge})
        ref = store.put_json({'schema': RECEIPT_SCHEMA, **common, **identity,
                              'verdict': label, 'original_sha256': original.sha256})
        rows.append({**identity, 'receipt': ref.to_dict()})
        outcomes.append({**identity, 'task_status': state, 'scored': label is not None,
                         'original': original.to_dict()})
    cohort = store.put_json({'schema': COHORT_SCHEMA, **common, 'cases': rows})
    load_recorded_cases(store, cohort)  # Check duplicates and all receipt bindings.
    return cohort, outcomes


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
