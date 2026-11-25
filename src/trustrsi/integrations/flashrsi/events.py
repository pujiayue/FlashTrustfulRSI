"""Observe native events and resolve accepted checkpoints without selecting them."""

from contextlib import contextmanager
import re
from types import MethodType

from .snapshots import SnapshotAdapter


class EventAdapter:
    def __init__(self, snapshots=None):
        self._snapshots = snapshots if snapshots is not None else SnapshotAdapter()

    @contextmanager
    def capture(self, algorithm, native_dir, on_event):
        for part in ('snapshots', 'trajectories', 'working'):
            (native_dir / part).mkdir(parents=True)

        original = algorithm._record
        previous_directory = getattr(algorithm, '_run_dir', None)
        events = []

        def observe(instance, kind, payload):
            result = original(kind, payload)
            event = {'sequence': len(events) + 1, 'kind': kind}
            if kind == 'decision':
                event['decision'] = {key: payload[key] for key in
                                     ('kind', 'parent_id', 'candidate_id', 'accepted', 'commit_policy')
                                     if key in payload}
            event['native_sequence'] = getattr(instance, '_sequence', None)
            events.append(event)
            on_event(events)
            return result

        try:
            algorithm._run_dir = native_dir
            algorithm._record = MethodType(observe, algorithm)
            yield events
        finally:
            algorithm._record = original
            algorithm._run_dir = previous_directory

    @staticmethod
    def commit_policy(events):
        declared = {event['decision']['commit_policy'] for event in events
                    if 'commit_policy' in event.get('decision', {})}
        if len(declared) > 1:
            raise ValueError('Conflicting native commit policies in a single audit')
        return next(iter(declared), None)

    def accepted_checkpoints(self, native_dir, events, indices):
        if not indices:
            return {}
        accepted = [event['decision']['candidate_id'] for event in events
                    if event.get('decision', {}).get('accepted') is True and event['decision'].get('candidate_id')]
        checkpoints = {}
        for index in indices:
            if index > len(accepted):
                continue
            snapshot_id = accepted[index - 1]
            if not re.fullmatch(r'[a-f0-9]{64}', snapshot_id):
                raise ValueError('Invalid native checkpoint identity')
            checkpoints[index] = self._snapshots.load_verified(
                native_dir / 'snapshots' / f'{snapshot_id}.json', snapshot_id=snapshot_id,
                error_message='Native checkpoint identity mismatch',
            )
        return checkpoints
