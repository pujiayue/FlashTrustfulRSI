"""Separate receipt verification from permission to repeat model work."""
import re

from trustrsi.core.types import AuditSchedule
from trustrsi.integrations.flashrsi.runtime import execution_role_slug


def replayable_invocations(tails):
    """Read invocation identities exposed by already verified replay adapters."""
    found=set();seen=set()

    def visit(value):
        if value is None or id(value) in seen:return
        seen.add(id(value))
        if isinstance(value,(tuple,list)):
            for item in value:visit(item)
            return
        invocation=getattr(value,'invocation',None)
        if isinstance(invocation,str) and re.fullmatch(r'[a-z][a-z0-9-]*-\d{6}',invocation):
            found.add(invocation)
        verified = getattr(value, 'verified_target_invocations', ())
        found.update(name for name in verified if isinstance(name, str)
                     and re.fullmatch(r'[a-z][a-z0-9-]*-\d{6}', name))
        nested=getattr(value,'tails',{})
        if isinstance(nested,dict):
            found.update(key for key in nested if isinstance(key,str) and
                         re.fullmatch(r'[a-z][a-z0-9-]*-\d{6}',key))
            for item in nested.values():visit(item)

    for tail in tails:visit(tail)
    return tuple(sorted(found))


def require_reconciled_dispatch(plan,spec):
    """Reject an unsealed paid target unit unless its actual calls can replay.

    A missing role JSON does not mean its model never ran. Complete graded units
    may be copied; a verified conversation tail may resume its own invocation.
    Merely verifying the old ledgers is insufficient to start that role again.
    """
    cached=set(plan['cached'])
    replayable=set(plan.get('replayable_invocations',()))
    schedule=AuditSchedule(**spec.get('audit_schedule',{'frozen_repeats':int(spec.get('frozen_control',False))}))
    roles=[('initial',schedule.repeats),('selected',schedule.repeats),('frozen',schedule.frozen_repeats)]
    roles.extend((f'checkpoint-{index}',1) for index in schedule.checkpoint_indices
                 if f'checkpoint-{index}' in plan.get('snapshots',{}))
    for audit in spec['audits']:
        name=audit['name']
        if name in plan['complete']:continue
        identities={}
        for role,count in roles:
            for repeat in range(1,count+1):
                slug=execution_role_slug(f'{name}-{role}'+('' if repeat==1 else f'-rep{repeat}'))
                if slug in identities:raise ValueError('Audit role labels collide')
                identities[slug]=(name,role,repeat)
        patterns={slug:re.compile(r'^'+re.escape(slug)+r'-(\d{6})-') for slug in identities}
        for ledger in plan['ledgers'].values():
            for call in ledger['calls']:
                ident=call.get('call_id','')
                if call['state']!='success':continue
                match=next(((slug,matched) for slug,pattern in patterns.items()
                            if (matched:=pattern.match(ident))),None)
                if match is not None:
                    slug,matched=match
                    if identities[slug] in cached or ident[:matched.end()-1] in replayable:continue
                elif not any(ident.startswith(slug+'-') for slug in identities):continue
                raise ValueError('Successful target calls lack a sealed audit or verified replay tail: '+name+
                                 '. Reconcile existing receipts before dispatch; do not repeat inference.')
