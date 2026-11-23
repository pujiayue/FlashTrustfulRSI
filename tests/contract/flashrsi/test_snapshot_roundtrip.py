from .fixtures import NativeContract


class NativeSnapshotTests(NativeContract):
    def test_native_snapshot_bytes_identity_and_null_receipts(self):
        original = self.miniagent().snapshot
        adapter = self.adapter.snapshots
        path, reference = self.root / 'snapshot.json', self.root / 'reference.json'
        adapter.save(original, path)
        original.save(reference)
        self.assertEqual(path.read_bytes(), reference.read_bytes())
        self.assertEqual(adapter.receipt(original, path)['id'], original.id)
        loaded = adapter.load_verified(path, checksum=adapter.checksum(path), snapshot_id=original.id)
        self.assertEqual(adapter.identity(loaded), original.id)
        for wrong in ({'checksum': None}, {'snapshot_id': None}, {'checksum': 'bad'}):
            with self.assertRaisesRegex(ValueError, 'checksum or identity'):
                adapter.load_verified(path, **wrong)
