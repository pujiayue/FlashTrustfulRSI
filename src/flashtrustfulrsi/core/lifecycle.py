"""Shared invocation and evidence handling for public components."""

from dataclasses import replace

from .registry import discover, instantiate, missing_dependencies
from .capabilities import check_declarations, unmet_requirements
from .plugins import Services
from .results import ComponentStatus, ExecutionReceipt, content_digest, require_identifier


class ComponentBlocked(RuntimeError):
    pass


class PluginRunner:
    def __init__(self, services: Services, capabilities):
        check_declarations(capabilities)
        if services.artifact_store is None or services.evidence_ledger is None:
            raise ValueError('PluginRunner needs run-scoped artifact store and ledger')
        self.services, self.capabilities = services, dict(capabilities)
        self.catalog = discover()

    def prepare(self, name, kind, *, methods, passive=False):
        spec = self.catalog.get(name)
        if spec is None or spec.kind != kind:
            raise ValueError(f'Unknown {kind} plugin: {name}')
        missing, denied = unmet_requirements(spec.requires, self.capabilities)
        dependencies = missing_dependencies(spec)
        if denied or missing or dependencies:
            raise ComponentBlocked(f'{name}: missing capabilities {missing}, denied {denied}, dependencies {dependencies}')
        scoped = replace(self.services, artifact_store=None, evidence_ledger=None, runtime=None,
                         harness_factory=None, benchmark_factory=None) if passive else self.services
        item = instantiate(spec, scoped)
        if getattr(item, 'name', None) != name or any(not callable(getattr(item, method, None)) for method in methods):
            raise TypeError(f'{name} does not implement its {kind} contract')
        return item

    def record(self, name, step, result, *, refs=(), status=ComponentStatus.OK):
        require_identifier(name)
        refs = tuple(dict.fromkeys((*refs, *getattr(result, 'evidence_refs', ()))))
        for ref in refs:
            self.services.artifact_store.get(ref)
        artifact = self.services.artifact_store.put_json(result)
        event_id = content_digest((name, step))
        self.services.evidence_ledger.append(event_id, 'component-result', refs=(artifact, *refs),
                                             details={'component': name, 'step': step, 'status': status})
        if self.services.logger:
            self.services.logger.info('%s %s %s', name, step, status)
        return artifact

    def failure(self, name, step, error):
        status = ComponentStatus.BLOCKED if isinstance(error, ComponentBlocked) else ComponentStatus.INVALID
        return self.record(name, step, ExecutionReceipt(name, status, error_category=type(error).__name__),
                           status=status)
