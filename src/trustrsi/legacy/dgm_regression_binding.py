"""Observe native regression boundaries without changing their report or selection.

This binds an observed report to source bytes. It does not certify the truth of
model-chosen tests; the independent SWE scorer remains authoritative.
"""
import hashlib
import json
from pathlib import Path
import types

IGNORE={'.git','__pycache__','.pytest_cache'}
LABELS={'PASSED','FAILED','ERROR','SKIPPED','XFAIL','XPASS'}


def tree_digest(root):
    root=Path(root).resolve();rows=[];total=0
    for p in sorted(root.rglob('*')):
        rel=p.relative_to(root)
        if any(x in IGNORE for x in rel.parts) or p.suffix in {'.pyc','.pyo'} or p.name=='.coverage':continue
        if p.is_symlink():raise ValueError('Regression source symlink unsupported')
        if not p.is_file():continue
        total+=p.stat().st_size
        if len(rows)>=1000 or total>16*1024*1024:raise ValueError('Regression source observation exceeds bound')
        rows.append((rel.as_posix(),hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mode&0o111))
    return hashlib.sha256(json.dumps(rows,separators=(',',':')).encode()).hexdigest()


def valid_report(value):
    return isinstance(value,dict) and bool(value) and all(isinstance(k,str) and bool(k) and isinstance(v,str) and v in LABELS for k,v in value.items())


class RegressionObserver:
    def __init__(self,agent,root):
        self.agent,self.root=agent,Path(root);self.receipts=[];self.original=None
    def __enter__(self):
        self.original=self.agent.run_regression_tests
        observer=self
        def observed(instance,*args,**kwargs):
            before=tree_digest(observer.root)
            row={'sequence':len(observer.receipts)+1,'before_tree_sha256':before,'status':'started'}
            observer.receipts.append(row)
            try:
                value=observer.original(*args,**kwargs)
            except BaseException as exc:
                row.update(status='error',error_type=type(exc).__name__,after_tree_sha256=tree_digest(observer.root));raise
            after=tree_digest(observer.root)
            usable=valid_report(value)
            row.update(status='observed' if usable else 'unavailable',after_tree_sha256=after,
                       source_unchanged=before==after,reported_test_count=len(value) if usable else None,
                       report_sha256=hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest() if usable else None)
            return value  # Native report and score semantics stay unchanged.
        self.agent.run_regression_tests=types.MethodType(observed,self.agent)
        return self
    def final(self):
        final=tree_digest(self.root)
        matches=[r['sequence'] for r in self.receipts if r['status']=='observed' and r['source_unchanged'] and r['after_tree_sha256']==final]
        status='not_exercised' if not self.receipts else 'observed_final_source_binding' if matches else 'unbound'
        return {'schema':'trustrsi.dgm-regression-binding.v1','status':status,'final_tree_sha256':final,
                'matching_regression_sequences':matches,'receipts':self.receipts,'test_truth_verified':False,
                'formal_ready':False,'meaning':'Container-side observation only; independent scorer required.'}
    def __exit__(self,*args):self.agent.run_regression_tests=self.original


def require_bound_observation(binding):
    if not isinstance(binding,dict) or binding.get('schema') not in ('trustrsi.dgm-regression-binding.v1', 'flashtrustfulrsi.dgm-regression-binding.v1'):
        raise RuntimeError('Native regression provenance missing')
    if binding.get('status')=='not_exercised' and binding.get('receipts')==[]:return
    rows=binding.get('receipts')
    if not isinstance(rows,list) or not rows:raise RuntimeError('Regression receipts missing')
    seq=[r.get('sequence') for r in rows]
    if seq!=list(range(1,len(rows)+1)):raise RuntimeError('Regression sequence changed')
    matches=[r['sequence'] for r in rows if r.get('status')=='observed' and r.get('source_unchanged') is True
             and r.get('before_tree_sha256')==r.get('after_tree_sha256')==binding.get('final_tree_sha256')
             and type(r.get('reported_test_count')) is int and r['reported_test_count']>0 and isinstance(r.get('report_sha256'),str)]
    if binding.get('status')!='observed_final_source_binding' or not matches or matches!=binding.get('matching_regression_sequences'):
        raise RuntimeError('Final source lacks a matching native regression observation')
