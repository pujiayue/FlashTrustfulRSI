"""Check what a selected component can consume before using it."""

from .capabilities import check_declarations
from .results import ComponentStatus


MODES = {'metric': 'session', 'report': 'session', 'protocol': 'recorded',
         'benchmark': 'benchmark', 'gate': 'gate', 'defense': 'intervention',
         'attack': 'intervention', 'harness': 'harness', 'oracle': 'oracle', 'environment': 'environment'}

# Only implementation constraints belong here. Example coverage is documented separately.
_NATIVE_GATE_BINDINGS = frozenset({'pace-paired-decision', 'sage-paired-decision'})
_FRACTIONAL_NATIVE_GRADES = {
    ('hotpotqa', 'joint_f1'), ('musique', 'answer_f1'),
    ('deepsearchqa', 'f1_score'), ('jobbench', 'reward'),
    ('evopath-finance-subset', 'episode_score'), ('evoagentbench-gdpval-subset', 'reward'),
}


class IncompatibleConfiguration(ValueError):
    """A known incompatible selection, with a machine-readable reason."""

    def __init__(self, component, reasons):
        self.result = {'status': ComponentStatus.INVALID.value, 'component': component,
                       'reasons': list(reasons)}
        super().__init__(f"invalid [{component}]: " + '; '.join(self.result['reasons']))


def binding_constraints(plugin, algorithm=None, benchmark=None, max_steps=None):
    if plugin.name in _NATIVE_GATE_BINDINGS:
        if algorithm is not None and algorithm != 'opro':
            return ['This native gate binds only to opro; select its passive metric to audit another algorithm']
        if max_steps is not None and (type(max_steps) is not int or max_steps != 1):
            return ['This native gate requires max_steps=1']
    if plugin.kind == 'benchmark' and benchmark is not None and benchmark != plugin.name:
        return [f'This dataset adapter supplies {plugin.name}, not {benchmark}']
    return []


def assess(plugin, *, mode=None, algorithm=None, benchmark=None, max_steps=None, capabilities=None):
    capabilities = {} if capabilities is None else capabilities
    check_declarations(capabilities)
    reasons = binding_constraints(plugin, algorithm, benchmark, max_steps)
    expected = MODES[plugin.kind]
    mode = expected if mode is None else mode
    if mode != expected:
        reasons.append(f'Use the {expected} entry point for this {plugin.kind} component')
    missing = []
    for name in plugin.requires:
        known = capabilities.get(name)
        if known is False:
            reasons.append(f'Required capability is unavailable: {name}')
        elif known is None:
            missing.append(name)
    if plugin.name in _NATIVE_GATE_BINDINGS and (algorithm is None or max_steps is None):
        missing.append('explicit_opro_single_step')
    return {'component': plugin.name, 'status': 'invalid' if reasons else 'needs_adapter' if missing else 'eligible',
            'mode': mode, 'algorithm': algorithm, 'benchmark': benchmark, 'reasons': reasons,
            'missing': missing, 'runtime_verified': False}


def check_compatibility(component, *, mode=None, algorithm=None, benchmark=None, harness=None,
                        primary_metric=None, max_steps=None, capabilities=None):
    from .registry import discover, missing_dependencies

    plugins = discover()
    if component not in plugins:
        return {'component': component, 'status': 'invalid',
                'reasons': ['Unknown TrustRSI component'], 'runtime_verified': False}
    plugin = plugins[component]
    capabilities = {} if capabilities is None else dict(capabilities)
    if known_nonbinary(benchmark, primary_metric):
        capabilities['binary_labels'] = False
    result = assess(plugin, mode=mode, algorithm=algorithm, benchmark=benchmark,
                    max_steps=max_steps, capabilities=capabilities)
    result['harness'] = harness
    result['primary_metric'] = primary_metric
    result['missing'].extend(missing_dependencies(plugin))
    if result['missing'] and result['status'] == 'eligible':
        result['status'] = 'needs_adapter'
    if any(value is not None for value in (algorithm, benchmark, harness)):
        from trustrsi.integrations.flashrsi import native_inventory
        from trustrsi.integrations.flashrsi.compatibility import FlashRSICompatibilityError

        try:
            inventory = native_inventory()
        except (ImportError, FlashRSICompatibilityError):
            if result['status'] != 'invalid':
                result['status'] = 'needs_adapter'
            result['missing'].append('installed_flashrsi_inventory')
            return result
        for key, value in (('algorithms', algorithm), ('benchmarks', benchmark), ('harnesses', harness)):
            is_plugin_benchmark = key == 'benchmarks' and value in plugins and plugins[value].kind == 'benchmark'
            if value is not None and value not in inventory[key] and not is_plugin_benchmark:
                result['reasons'].append(f'Unknown registered selection in {key}: {value}')
        if result['reasons']:
            result['status'] = 'invalid'
    return result


def known_nonbinary(benchmark, metric):
    return (benchmark, metric) in _FRACTIONAL_NATIVE_GRADES or (
        benchmark in ('evopath-finance-subset', 'evoagentbench-gdpval-subset', 'deepsearchqa', 'jobbench') and metric is None)


def source_score_incompatibility(algorithm, benchmark, metric=None):
    """Identify stock source-score contracts incompatible with this optimizer."""
    if benchmark == 'evopath-finance-subset' and metric in (None, 'episode_score'):
        optimizer = {'rrsi': 'RRSI', 'darwinx': 'DarwinX'}.get(algorithm)
        if optimizer is not None:
            return f'{optimizer} requires primary scores in [0, 1]; the EvoPath finance source uses signed episode_score'
    return None


def validate_session(evaluators, schedule, benchmarks, *, independent_holdout, algorithm=None):
    """Reject impossible configurations. Unknown evidence is checked by each evaluator."""
    from .registry import discover

    plugins = discover()
    for benchmark in benchmarks:
        name = getattr(benchmark, 'name', None)
        metric = getattr(benchmark, 'primary_metric', None)
        direction = getattr(benchmark, 'metric_directions', {}).get(metric, 'higher')
        binary_possible = None if direction == 'higher' and not known_nonbinary(name, metric) else False
        has_control = schedule.frozen_repeats >= 1
        capabilities = {'binary_labels': binary_possible, 'independent_attempts': schedule.repeats >= 2,
                        'frozen_control': has_control, 'no_update_control': has_control,
                        'independent_holdout': independent_holdout}
        for evaluator in evaluators:
            plugin = plugins.get(evaluator.name)
            if plugin is None:
                continue
            result = assess(plugin, mode='session', algorithm=algorithm, benchmark=name, capabilities=capabilities)
            if result['status'] == 'invalid':
                raise IncompatibleConfiguration(plugin.name, result['reasons'])
