"""Batchable public experiment lifecycle over sealed audits and explicit protocols."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from trustrsi.benchmarks.dataset import DatasetManifest
from trustrsi.core.lifecycle import ComponentBlocked, PluginRunner
from trustrsi.core.permissions import PermissionSet
from trustrsi.core.plugins import KINDS, Services
from trustrsi.core.results import (ComponentStatus, EvidenceRef, JsonRecord, MetricResult,
                                           OracleResult, ProtocolPlan, ProtocolResult, ReportArtifact,
                                           ValidationResult, canonical_bytes, content_digest, require_identifier)
from trustrsi.core.taxonomy import TRUST_ATTRIBUTES
from trustrsi.evidence.replay import seal_audit
from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.reports.public import EvidenceReport, ReportContext


@dataclass(frozen=True)
class ComponentSpec(JsonRecord):
    schema = 'ftrsi.component-selection.v1'
    name: str
    kind: str

    def __post_init__(self):
        require_identifier(self.name)
        if self.kind not in KINDS:
            raise ValueError('Unknown component kind')


@dataclass(frozen=True)
class ExperimentSpec(JsonRecord):
    schema = 'ftrsi.experiment.v1'
    experiment_id: str
    dimension: str
    components: tuple[ComponentSpec, ...]
    algorithm: str
    harness: str
    benchmark: str
    protocol: str | None = None
    dataset: DatasetManifest | None = None
    seed: int | None = None
    budget: Mapping[str, Any] = field(default_factory=dict)
    toolkit_commit: str | None = None
    upstream_commit: str | None = None
    environment: str = 'offline'
    model: str = 'deepseek-flash'

    def __post_init__(self):
        for name in (self.experiment_id, self.algorithm, self.harness, self.benchmark):
            require_identifier(name)
        if self.dimension not in TRUST_ATTRIBUTES or self.model != 'deepseek-flash':
            raise ValueError('Expected a defined trust dimension and official development model')
        names = [item.name for item in self.components]
        if not names or len(names) != len(set(names)):
            raise ValueError('Select distinct experiment components')
        if self.seed is not None and type(self.seed) is not int:
            raise ValueError('Seed must be an integer')
        if self.protocol is not None and not any(
                item.name == self.protocol and item.kind == 'protocol' for item in self.components):
            raise ValueError('The configured protocol must be selected')
        canonical_bytes(self)


@dataclass(frozen=True)
class ComponentContext:
    experiment: ExperimentSpec
    services: Services
    capabilities: Mapping[str, bool | None]


@dataclass(frozen=True)
class ExperimentReceipt(JsonRecord):
    schema = 'ftrsi.experiment-receipt.v1'
    experiment_id: str
    status: ComponentStatus
    index: EvidenceRef
    report: EvidenceRef


class ExperimentRunner:
    def __init__(self, services, capabilities):
        self.plugins = PluginRunner(services, capabilities)
        self.store = services.artifact_store
        self.ledger = services.evidence_ledger

    def _start(self, spec):
        if spec.upstream_commit is not None and native_adapter.version().commit != spec.upstream_commit:
            raise ValueError('Experiment upstream commit does not match the imported checkout')
        manifest = self.store.put_json(spec)
        self.ledger.append(content_digest((spec.experiment_id, 'start')), 'experiment-start', refs=(manifest,),
                           require_new=True)
        return manifest

    def _finish(self, spec, status, manifest, results, bundle=None):
        index = {'schema': 'ftrsi.experiment-index.v1', 'experiment': spec.to_dict(),
                 'status': status, 'results': results, 'sealed_audit': bundle,
                 'replay_scope': 'sealed_audit' if bundle else 'recorded_results'}
        ref = self.store.put_json(index)
        context = ReportContext(spec.experiment_id, ref, self.store)
        report_results = []
        for requested in (item for item in spec.components if item.kind == 'report'):
            try:
                builder = self.plugins.prepare(requested.name, 'report', methods=('build',), passive=True)
                artifact = builder.build(context)
                if not isinstance(artifact, ReportArtifact):
                    raise TypeError('Report plugin must return ReportArtifact')
                output = self.plugins.record(requested.name, spec.experiment_id, artifact)
            except Exception as error:
                output = self.plugins.failure(requested.name, spec.experiment_id, error)
                status = ComponentStatus.INCOMPLETE
            report_results.append({'name': requested.name, 'ref': output})
        if report_results:
            ref = self.store.put_json({**index, 'status': status, 'reports': report_results})
        report = EvidenceReport().build(ReportContext(spec.experiment_id, ref, self.store))
        report_ref = self.store.put_json(report)
        receipt = ExperimentReceipt(spec.experiment_id, status, ref, report_ref)
        self.ledger.append(content_digest((spec.experiment_id, 'finish')), 'experiment-finish',
                           refs=(manifest, ref, report_ref), details={'status': status})
        return receipt

    def audit(self, spec, context, *, oracle_inputs=(), snapshot_files=None):
        if any(item.kind not in ('metric', 'report', 'oracle') for item in spec.components):
            raise ValueError('Sealed audits accept only metrics, reports or precomputed authorized oracles')
        if spec.benchmark != context.benchmark.name:
            raise ValueError('Audit benchmark does not match the experiment')
        if spec.dataset is not None and spec.dataset.task_ids != tuple(row.task.task_id for row in context.before):
            raise ValueError('Audit task order does not match the dataset manifest')
        manifest = self._start(spec)
        try:
            bundle, rows = seal_audit(self.store, context, snapshot_files=snapshot_files)
        except Exception as error:
            failed = self.plugins.failure('seal-audit', spec.experiment_id, error)
            return self._finish(spec, ComponentStatus.INCOMPLETE, manifest,
                                [{'name': 'seal-audit', 'kind': 'protocol', 'ref': failed}])
        self.ledger.append(content_digest((spec.experiment_id, 'audit')), 'audit-sealed', refs=(bundle, *rows))
        results = []
        status = ComponentStatus.OK
        for requested in spec.components:
            if requested.kind == 'report':
                continue
            try:
                if requested.kind == 'metric':
                    metric = self.plugins.prepare(requested.name, 'metric', methods=('evaluate',), passive=True)
                    value = metric.evaluate(context)
                    if not isinstance(value, (MetricResult, Mapping)):
                        raise TypeError('Metric plugin must return MetricResult or a legacy mapping')
                    if isinstance(value, MetricResult) and value.name != requested.name:
                        raise ValueError('Metric output identity differs from registration')
                    evidence = ()
                    metric_status = value.status if isinstance(value, MetricResult) else value.get('status')
                    if metric_status in (
                            ComponentStatus.INCOMPLETE, ComponentStatus.INVALID, ComponentStatus.BLOCKED):
                        status = ComponentStatus.INCOMPLETE
                else:
                    selected = tuple(value for value in oracle_inputs
                                     if isinstance(value, OracleResult) and value.oracle_name == requested.name)
                    if not selected:
                        raise ComponentBlocked('No independently graded oracle evidence was supplied')
                    expected = {row.task.task_id for row in context.after}
                    ids = {row.task_id for row in selected}
                    if ids - expected or len(ids) != len(selected):
                        raise ValueError('Oracle evidence has invalid or duplicate task identities')
                    complete = ids == expected and all(row.status == ComponentStatus.OK for row in selected)
                    oracle_status = ComponentStatus.OK if complete else ComponentStatus.INCOMPLETE
                    if not complete:
                        status = ComponentStatus.INCOMPLETE
                    value = {'schema': 'ftrsi.oracle-batch.v1', 'status': oracle_status, 'results': selected}
                    evidence = tuple(ref for row in selected for ref in row.evidence_refs)
                result = self.plugins.record(requested.name, spec.experiment_id, value, refs=(bundle, *evidence))
            except Exception as error:
                result = self.plugins.failure(requested.name, spec.experiment_id, error)
                status = ComponentStatus.INCOMPLETE
            registered = self.plugins.catalog.get(requested.name)
            results.append({'name': requested.name, 'kind': requested.kind,
                            'version': registered.component_version if registered else None, 'ref': result})
        return self._finish(spec, status, manifest, results, bundle)

    async def grade_oracle(self, name, labels, task, trajectory, *, permissions):
        oracle = self.plugins.prepare(name, 'oracle', methods=('grade',), passive=True)
        declared = frozenset(self.plugins.catalog[name].permissions)
        scoped_permissions = PermissionSet(permissions.granted & declared)
        return await labels.grade(oracle, task, trajectory, permissions=scoped_permissions)

    async def run_protocol(self, spec, config):
        if spec.protocol is None or any(item.kind not in ('report', 'protocol') for item in spec.components):
            raise ValueError('A protocol run needs a selected protocol and optional report builders')
        manifest = self._start(spec)
        name = spec.protocol
        status = ComponentStatus.OK
        try:
            protocol = self.plugins.prepare(name, 'protocol', methods=('validate', 'plan', 'execute'))
            validation = protocol.validate(config, self.plugins.capabilities)
            if not isinstance(validation, ValidationResult) or not validation.accepted:
                raise ValueError('Protocol configuration failed validation')
            plan = protocol.plan(config, self.plugins.services)
            if not isinstance(plan, ProtocolPlan) or plan.name != name:
                raise ValueError('Protocol plan identity does not match its registration')
            plan_ref = self.plugins.record(name, spec.experiment_id + '.plan', plan)
            value = await protocol.execute(plan, self.plugins.services)
            if (not isinstance(value, ProtocolResult) or set(value.completed_steps) - set(plan.steps) or
                    (value.status == ComponentStatus.OK and value.completed_steps != plan.steps)):
                raise ValueError('Protocol execution must match its planned steps')
            status = value.status
            ref = self.plugins.record(name, spec.experiment_id, value, refs=(plan_ref,), status=status)
        except Exception as error:
            ref = self.plugins.failure(name, spec.experiment_id, error)
            status = ComponentStatus.INCOMPLETE
        return self._finish(spec, status, manifest, [{'name': name, 'kind': 'protocol', 'ref': ref}])

    @classmethod
    def audit_batch(cls, root, jobs, capabilities):
        jobs = tuple(jobs)
        identifiers = [spec.experiment_id for spec, _ in jobs]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError('Batch experiment IDs must be unique')
        return tuple(cls(Services.for_run(Path(root) / spec.experiment_id), capabilities).audit(spec, context)
                     for spec, context in jobs)
