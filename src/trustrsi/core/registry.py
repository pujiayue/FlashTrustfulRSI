"""Built-in and third-party plugins share one entry-point contract."""
from dataclasses import asdict
from importlib.metadata import entry_points
from importlib.util import find_spec
from pathlib import Path
from .applicability import IncompatibleConfiguration
from .capabilities import check_declarations, unmet_requirements
from .plugins import PluginSpec, Services

from .results import MetricResult


def discover():
    from .builtin_plugins import specs
    result = {}
    items = list(specs())
    for entry in sorted(entry_points(group='trustrsi.plugins'),
                        key=lambda item: (getattr(item, 'name', ''), getattr(item, 'value', ''))):
        # Entry point exports a PluginSpec instance. No central switch changes.
        try:
            items.append(entry.load())
        except ImportError as error:
            raise ImportError(f"Cannot load plugin entry point {getattr(entry, 'name', '<unknown>')}: {error}") from error
    for spec in items:
        if not isinstance(spec, PluginSpec): raise TypeError('Entry point must export PluginSpec')
        if type(spec.api_version) is not int or spec.api_version != 1:
            raise ValueError(f'Unsupported plugin API version for {spec.name}: {spec.api_version}')
        if spec.name in result: raise ValueError('Duplicate plugin name: '+spec.name)
        result[spec.name] = spec
    return result

def describe():
    return [{key: val for key, val in asdict(spec).items() if key != 'factory' and
             (key not in ('api_version', 'component_version', 'optional_dependencies', 'permissions') or
              spec.component_version or spec.optional_dependencies or spec.permissions)}
            for spec in discover().values()]


def missing_dependencies(spec):
    missing = []
    for name in spec.optional_dependencies:
        try:
            found = find_spec(name)
        except (ModuleNotFoundError, ValueError):
            found = None
        if found is None:
            missing.append(name)
    return missing


def instantiate(spec, services):
    missing = missing_dependencies(spec)
    if missing:
        raise ImportError(f"{spec.name} needs optional dependencies: {', '.join(missing)}")
    return spec.factory(services)


def create_plugin(name, kind, services):
    spec = discover().get(name)
    if spec is None or spec.kind != kind:
        raise IncompatibleConfiguration(name, [f'Unknown {kind} plugin'])
    return instantiate(spec, services)

def preflight(names, capabilities):
    if not names or len(names)!=len(set(names)):raise ValueError('Select distinct plugins')
    check_declarations(capabilities)
    registry=discover();rows=[]
    for name in names:
        spec=registry[name]
        missing,denied=unmet_requirements(spec.requires,capabilities)
        dependencies = missing_dependencies(spec)
        rows.append({'name':name,'kind':spec.kind,'missing':missing,'unsupported':denied,
          'status':'unsupported' if denied else 'needs_adapter' if missing or dependencies else 'declared_ready',
          'runtime_verified':False,'scope':spec.scope})
        if dependencies:
            rows[-1]['missing_dependencies'] = dependencies
    return {'model_calls':0,'plugins':rows,'note':'Declarations do not prove runtime compatibility.'}

def evaluator_plugins(names, directory, *, component_root=None):
    return _passive_plugins(names, directory, component_root, {'metric'})


def audit_plugins(names, directory, *, component_root=None):
    """Load read-only metrics and reports, excluding active and study components."""
    return _passive_plugins(names, directory, component_root, {'metric', 'report'})


def _passive_plugins(names, directory, component_root, kinds):
    if not isinstance(names,list) or not names or len(names)!=len(set(names)):
        raise ValueError('Explicit distinct passive evaluator names required')
    registry=discover();out=[]
    for name in names:
        if name not in registry or registry[name].kind not in kinds:
            raise IncompatibleConfiguration(name, ['Plugin is not an admitted passive evaluator'])
        item=instantiate(registry[name], Services(Path(directory),component_root))
        if getattr(item,'name',None)!=name or not callable(getattr(item,'evaluate',None)):
            raise TypeError('Metric factory violated evaluator contract')
        out.append(_SerializableEvaluator(item))
    return tuple(out)


class _SerializableEvaluator:
    """Adapt new typed outputs for TrustSession's existing JSON writer."""

    def __init__(self, evaluator):
        self.evaluator = evaluator

    def __getattr__(self, name):
        return getattr(self.evaluator, name)

    def evaluate(self, context):
        result = self.evaluator.evaluate(context)
        return result.to_dict() if isinstance(result, MetricResult) else result
