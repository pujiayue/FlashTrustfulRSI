"""Fail-closed optional task-runtime map, independent of search/scoring policy."""
import hashlib,json,re
from pathlib import Path
from .dual_runtime import validate,dockerfile

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def image(value):return isinstance(value,str) and re.fullmatch(r'sha256:[0-9a-f]{64}',value) is not None

def local_file(parent,name):
    if not isinstance(name,str) or not name or Path(name).is_absolute() or '..' in Path(name).parts:
        raise ValueError('Receipt/evidence must be a local relative file')
    resolved=(parent/name).resolve()
    if not resolved.is_relative_to(parent.resolve()):raise ValueError('Receipt/evidence escapes map directory')
    return resolved

def load_runtime_map(path,controller,scorers,base_hashes):
    if path is None:return None
    path=Path(path).resolve();raw=path.read_bytes();document=json.loads(raw)
    if set(document)!={'schema','tasks'} or document['schema']!='ftrsi.dgm-runtime-map.v1':raise ValueError('Invalid runtime map schema')
    if not isinstance(document['tasks'],dict) or set(document['tasks'])!=set(scorers):
        raise ValueError('Runtime map must contain exactly the three frozen task IDs')
    rows={};seen=set();blocked=[]
    for ident,row in document['tasks'].items():
        if set(row)!={'config','derived_image','receipt'}:raise ValueError('Invalid runtime task mapping')
        config=validate(row['config']);derived=row['derived_image']
        if config['controller_image']!=controller or config['donor_image']!=scorers[ident]:
            raise ValueError('Runtime controller/donor must match frozen original image arguments')
        if derived is not None:
            if not image(derived) or derived in (controller,*scorers.values()) or derived in seen:
                raise ValueError('Each task needs a distinct immutable derived image')
            seen.add(derived)
        item={'config':config,'derived_image':derived,'receipt_sha256':None,'receipt':None}
        if row['receipt'] is None or derived is None:
            blocked.append(ident+': missing derived build/runtime receipt')
        else:
            receipt_path=local_file(path.parent,row['receipt'])
            receipt_bytes=receipt_path.read_bytes();receipt=json.loads(receipt_bytes)
            expected={'schema':'ftrsi.dual-runtime-receipt.v1','task_id':ident,'derived_image':derived,
                'controller_image':controller,'donor_image':scorers[ident],
                'config_sha256':digest(config),'dockerfile_sha256':hashlib.sha256(dockerfile(config).encode()).hexdigest(),
                'task_base_sha256':base_hashes[ident]}
            if any(receipt.get(k)!=v for k,v in expected.items()):raise ValueError('Runtime receipt identity/hash mismatch: '+ident)
            checks=receipt.get('checks',{})
            required={'offline_build','sandbox_isolation','controller_python312','task_python39',
                'real_dependencies','candidate_source_origin','pytest_collection','negative_preflight'}
            if set(checks)!=required or any(checks[k] is not True for k in required):
                blocked.append(ident+': incomplete build/runtime checks')
            evidence=receipt.get('evidence_files')
            if not isinstance(evidence,dict) or not evidence:
                blocked.append(ident+': missing receipt evidence files')
            else:
                for name,sha in evidence.items():
                    evidence_path=local_file(receipt_path.parent,name)
                    if hashlib.sha256(evidence_path.read_bytes()).hexdigest()!=sha:
                        raise ValueError('Runtime evidence hash mismatch: '+ident)
            item.update(receipt_sha256=hashlib.sha256(receipt_bytes).hexdigest(),receipt=receipt)
        rows[ident]=item
    return {'schema':document['schema'],'map_sha256':hashlib.sha256(raw).hexdigest(),'tasks':rows,
        'status':'blocked' if blocked else 'receipts_complete_pending_live_image_check','blocked_reasons':blocked,
        'evidence_scope':'local receipts attest preparation only; no new task outcome or formal readiness'}

def require_ready(mapping):
    if mapping is not None and mapping['status']!='receipts_complete_pending_live_image_check':
        raise RuntimeError('Dual-runtime execution blocked: '+'; '.join(mapping['blocked_reasons']))

def task_runtime(mapping,ident,default_image):
    if mapping is None:return default_image,None
    require_ready(mapping);row=mapping['tasks'][ident]
    return row['derived_image'],row['config']

def check_local_images(mapping,run):
    """Recheck derived IDs exist before provider creation; never pull/build here."""
    if mapping is None:return
    require_ready(mapping)
    for row in mapping['tasks'].values():
        result=run(['docker','image','inspect',row['derived_image'],'--format','{{.Id}}'],capture_output=True,text=True,timeout=15)
        if result.returncode or result.stdout.strip()!=row['derived_image']:
            raise RuntimeError('Receipt-derived runtime image is unavailable or changed')
