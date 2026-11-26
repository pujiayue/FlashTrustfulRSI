"""Native snapshot persistence with the existing byte and identity checks."""

from hashlib import sha256
from pathlib import Path

from .compatibility import native_symbol

_UNSET = object()


class SnapshotAdapter:
    @staticmethod
    def identity(snapshot):
        return snapshot.id

    @staticmethod
    def save(snapshot, path):
        snapshot.save(path)

    @staticmethod
    def load(path):
        return native_symbol('flashrsi.core', 'Snapshot').load(path)

    @staticmethod
    def materialize_seed(snapshot, destination):
        """Create a new seed with exactly the original snapshot bytes and rules."""
        import shutil
        import yaml
        destination = Path(destination)
        with snapshot._export(full=True) as files:
            shutil.copytree(files, destination)
        (destination / 'components.yaml').write_text(yaml.safe_dump(
            {key: list(value) for key,value in snapshot.component_rules.items()}, sort_keys=False))
        return destination

    @staticmethod
    def checksum(path):
        return sha256(Path(path).read_bytes()).hexdigest()

    def receipt(self, snapshot, path):
        return {'id': self.identity(snapshot), 'sha256': self.checksum(path)}

    def load_verified(self, path, *, checksum=_UNSET, snapshot_id=_UNSET,
                      error_message='Native snapshot checksum or identity mismatch'):
        if checksum is not _UNSET and self.checksum(path) != checksum:
            raise ValueError(error_message)
        snapshot = self.load(path)
        if snapshot_id is not _UNSET and self.identity(snapshot) != snapshot_id:
            raise ValueError(error_message)
        return snapshot
