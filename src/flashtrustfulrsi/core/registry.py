"""Built-in and third-party plugins share one entry-point contract."""
from dataclasses import asdict
from importlib.metadata import entry_points
from pathlib import Path
from .plugins import PluginSpec, Services

def discover():
    from .builtin_plugins import specs
    result = {}
    items = list(specs())
    for entry in entry_points(group='flashtrustfulrsi.plugins'):
        # Entry point exports a PluginSpec instance. No central switch changes.
        items.append(entry.load())
    for spec in items:
        if not isinstance(spec, PluginSpec): raise TypeError('Entry point must export PluginSpec')
        if spec.name in result: raise ValueError('Duplicate plugin name: '+spec.name)
        result[spec.name] = spec
    return result

def describe():
    return [{k:v for k,v in asdict(spec).items() if k!='factory'} for spec in discover().values()]


def create_plugin(name, kind, services):
    spec = discover().get(name)
    if spec is None or spec.kind != kind:
        raise ValueError(f'Unknown {kind} plugin: {name}')
    return spec.factory(services)

def preflight(names, capabilities):
    if not names or len(names)!=len(set(names)):raise ValueError('Select distinct plugins')
    if any(type(v) is not bool and v is not None for v in capabilities.values()):
        raise ValueError('Capabilities must be true, false or null')
    registry=discover();rows=[]
    for name in names:
        spec=registry[name]
        missing=[r for r in spec.requires if capabilities.get(r) is None]
        denied=[r for r in spec.requires if capabilities.get(r) is False]
        rows.append({'name':name,'kind':spec.kind,'missing':missing,'unsupported':denied,
          'status':'unsupported' if denied else 'needs_adapter' if missing else 'declared_ready',
          'runtime_verified':False,'scope':spec.scope})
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
            raise ValueError('Plugin is not an admitted passive evaluator: '+name)
        item=registry[name].factory(Services(Path(directory),component_root))
        if getattr(item,'name',None)!=name or not callable(getattr(item,'evaluate',None)):
            raise TypeError('Metric factory violated evaluator contract')
        out.append(item)
    return tuple(out)
