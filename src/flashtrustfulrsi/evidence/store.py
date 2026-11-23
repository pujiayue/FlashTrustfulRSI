"""Immutable artifacts and tamper-evident append-only execution events."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile

from flashtrustfulrsi.core.results import EvidenceRef, canonical_bytes, content_digest, require_identifier


class ArtifactStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    def put(self, data, *, media_type='application/octet-stream'):
        ref = EvidenceRef(hashlib.sha256(data).hexdigest(), len(data), media_type)
        target = self.directory / ref.sha256
        if not target.exists():
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as handle:
                temp = Path(handle.name)
                try:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                    try:
                        os.link(temp, target)
                    except FileExistsError:
                        pass
                finally:
                    temp.unlink()
        self.get(ref)
        return ref

    def put_json(self, document):
        return self.put(canonical_bytes(document), media_type='application/json')

    def get(self, ref):
        if not isinstance(ref, EvidenceRef):
            raise TypeError('Expected a validated evidence reference')
        data = (self.directory / ref.sha256).read_bytes()
        if len(data) != ref.size or hashlib.sha256(data).hexdigest() != ref.sha256:
            raise ValueError(f'Artifact hash or byte length mismatch: {ref.sha256}')
        return data

    def read_json(self, ref):
        if ref.media_type != 'application/json':
            raise ValueError('The evidence reference does not identify a JSON artifact')
        return json.loads(self.get(ref))


class EvidenceLedger:
    schema = 'ftrsi.ledger-event.v1'

    def __init__(self, path, store):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = store

    @contextmanager
    def _open(self):
        fd = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, 'a+b') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.seek(0)
            yield handle

    def _read(self, handle, *, verify_artifacts):
        events = []
        previous = None
        identities = set()
        for sequence, raw in enumerate(handle, 1):
            if not raw.endswith(b'\n'):
                raise ValueError('Interrupted ledger append: incomplete event')
            event = json.loads(raw)
            recorded_hash = event.pop('event_hash')
            if (event['sequence'] != sequence or event['previous_hash'] != previous or
                    event['schema'] != self.schema or content_digest(event) != recorded_hash or
                    event['event_id'] in identities):
                raise ValueError('Broken ledger sequence, identity or hash chain')
            if verify_artifacts:
                for ref in event['refs']:
                    self.store.get(EvidenceRef.from_dict(ref))
            identities.add(event['event_id'])
            events.append({**event, 'event_hash': recorded_hash})
            previous = recorded_hash
        return events

    def read(self, *, verify_artifacts=True):
        with self.path.open('rb') as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            return self._read(handle, verify_artifacts=verify_artifacts)

    def append(self, event_id, kind, *, refs=(), details=None, require_new=False):
        require_identifier(event_id)
        require_identifier(kind)
        refs = tuple(refs)
        ref_data = tuple(ref.to_dict() for ref in refs)
        fields = {'event_id': event_id, 'kind': kind, 'refs': list(ref_data),
                  'details': json.loads(canonical_bytes({} if details is None else details))}
        for ref in refs:
            self.store.get(ref)
        with self._open() as handle:
            events = self._read(handle, verify_artifacts=False)
            existing = next((event for event in events if event['event_id'] == event_id), None)
            if existing is not None:
                if require_new:
                    raise ValueError('This operation already has a ledger event')
                if any(existing[key] != value for key, value in fields.items()):
                    raise ValueError('Conflicting duplicate ledger event')
                return existing
            event = {**fields, 'schema': self.schema, 'sequence': len(events) + 1,
                     'previous_hash': events[-1]['event_hash'] if events else None}
            event['event_hash'] = content_digest(event)
            handle.write(canonical_bytes(event) + b'\n')
            handle.flush()
            os.fsync(handle.fileno())
            return event
