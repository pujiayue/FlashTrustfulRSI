"""Separate receipt verification from permission to repeat model work."""
import re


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
    for audit in spec['audits']:
        name=audit['name']
        if name in plan['complete']:continue
        role_prefix=re.compile(r'^'+re.escape(name)+r'-(?:initial|selected|frozen|checkpoint-\d+)(?:-|$)')
        identity=re.compile(r'^'+re.escape(name)+
            r'-(initial|selected|frozen|checkpoint-\d+)(?:-rep([1-9]\d*))?-(\d{6})-')
        for ledger in plan['ledgers'].values():
            for call in ledger['calls']:
                ident=call.get('call_id','')
                if call['state']!='success' or not role_prefix.match(ident):continue
                match=identity.match(ident)
                if match:
                    role,repeat,_=match.groups()
                    if (name,role,int(repeat or 1)) in cached:continue
                    if ident[:match.end()-1] in replayable:continue
                raise ValueError('Successful target calls lack a sealed audit or verified replay tail: '+name+
                                 '. Reconcile existing receipts before dispatch; do not repeat inference.')
