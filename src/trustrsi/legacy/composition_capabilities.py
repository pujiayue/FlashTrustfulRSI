"""Zero-call capability checks for the bounded developer runtime.

This is not a replacement registry for FlashRSI. It describes only the two
container bindings that this package's CLI actually supplies. Prepared native
Python collaborators can support additional upstream environments separately.
"""
from collections import Counter
from trustrsi.integrations.flashrsi.runtime import CONTEXT_HARNESSES


def runtime_capabilities(spec, pools, prepared_environments=()):
    """Inspect already-loaded Task.env values; never downloads or invokes a model."""
    blockers=[];observed={}
    harness=spec['harness']
    if harness not in CONTEXT_HARNESSES:
        blockers.append({'code':'harness_requires_prepared_runtime','harness':harness})
    names=[x['name'] for x in spec['audits']]
    if 'source' in names or len(names)!=len(set(names)):
        raise ValueError('Distinct audit pools must not shadow the source pool')
    configs={'source':spec['source'],**{x['name']:x['benchmark'] for x in spec['audits']}}
    if set(pools)!=set(configs):raise ValueError('Capability pools must match the selected recipe')
    for name,config in configs.items():
        rows=tuple(pools[name]);counts=Counter(getattr(x,'env',None) for x in rows)
        observed[name]={'benchmark':config['name'],'mode':config.get('mode'),'tasks':len(rows),
                        'task_environments':[{'environment':env,'count':count} for env,count in sorted(counts.items(),key=lambda x:str(x[0]))]}
        prepared=set(prepared_environments)
        if config.get('mode')!='context' and not set(counts)<=prepared:
            blockers.append({'code':'benchmark_mode_requires_prepared_runtime','pool':name,'mode':config.get('mode')})
        unsupported=[env for env in counts if env!='supplied_context' and env not in prepared]
        if unsupported:blockers.append({'code':'task_environment_requires_prepared_runtime','pool':name,'environments':sorted(unsupported,key=str)})
        if not rows:blockers.append({'code':'empty_task_pool','pool':name})
    return {'status':'blocked' if blockers else 'supported_by_bounded_runtime',
            'scope':'selected_recipe_task_environment_compatibility_only','harness':harness,
            'pools':observed,'blockers':blockers,'model_requests':0,
            'meaning':'No task execution, model availability, or all-registry runtime coverage is certified.'}
