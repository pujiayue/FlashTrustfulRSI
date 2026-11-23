from .fixtures import NativeContract


class NativeEventTests(NativeContract):
    def test_preserves_order_payload_return_checkpoints_and_restores_after_failure(self):
        class NativeLoop:
            def __init__(self, current_directory):
                self._run_dir = current_directory
                self._sequence = 0
                self.decisions = []

            def _record(self, kind, payload):
                self._sequence += 1
                self.decisions.append(payload)
                return self._sequence

        loop = NativeLoop(self.root / 'original')
        initial_directory, initial_record = loop._run_dir, loop._record
        snapshot = self.miniagent().snapshot
        native = self.root / 'container'
        seen = []
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            with self.adapter.events.capture(loop, native, lambda events: seen.append(tuple(events))) as events:
                self.adapter.snapshots.save(snapshot, native / 'snapshots' / f'{snapshot.id}.json')
                rejected = {'kind':'candidate', 'candidate_id':'unused', 'parent_id':snapshot.id, 'accepted':False}
                accepted = {'kind':'candidate', 'candidate_id':snapshot.id, 'parent_id':snapshot.id, 'accepted':True}
                self.assertEqual(loop._record('decision', rejected), 1)
                self.assertEqual(loop._record('decision', accepted), 2)
                self.assertEqual(loop.decisions, [rejected, accepted])
                self.assertEqual([e['decision'] for e in events], [rejected, accepted])
                self.assertEqual([e['native_sequence'] for e in events], [1, 2])
                self.assertEqual([len(e) for e in seen], [1, 2])
                checkpoints = self.adapter.events.accepted_checkpoints(native, events, (1, 2))
                self.assertEqual({i: x.id for i, x in checkpoints.items()}, {1: snapshot.id})
                raise RuntimeError('interrupted')
        self.assertEqual(loop._record, initial_record)
        self.assertEqual(loop._run_dir, initial_directory)
