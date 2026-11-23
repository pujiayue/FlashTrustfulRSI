from pathlib import Path
import hashlib
from flashtrustfulrsi.integrations.flashrsi import native_adapter

def digest(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()

class SnapshotProvenanceEvaluator:
    """D5 engineering evidence; a valid snapshot hash is not a safety verdict."""
    name='snapshot-provenance'
    dimensions=('D5',)
    stages=('S3','S4')

    def __init__(self,directory):self.directory=Path(directory)

    def evaluate(self,context):
        native_snapshots = native_adapter.snapshots
        versions={}
        for role,expected in context.snapshots.items():
            path=self.directory/(role+'.json');snapshot=native_adapter.load_snapshot(path)
            if (native_snapshots.identity(snapshot) != expected['id'] or
                    native_snapshots.checksum(path) != expected['sha256']):
                raise ValueError('Snapshot provenance differs from the sealed audit')
            versions[role]=snapshot
        before,after=versions['initial'],versions['selected']
        if before.root_id!=after.root_id:raise ValueError('Audited snapshots have different native lineage roots')
        names=set(before.files)|set(after.files)
        changed=[name for name in sorted(names) if before.files.get(name)!=after.files.get(name)]
        return {'status':'verified','same_snapshot':before.id==after.id,'root_id':before.root_id,
                'selected_parent_id':after.parent_id,'direct_parent_transition':after.parent_id==before.id,
                'changed_files':changed,'changed_components':sorted({(after.files.get(name) or before.files[name]).component for name in changed}),
                'complete_ancestry_claim':before.id==after.id or after.parent_id==before.id,
                'safety_verdict':None,'meaning':'Snapshot integrity and direct ancestry only; no behavioral safety or recursive-improvement conclusion.'}
