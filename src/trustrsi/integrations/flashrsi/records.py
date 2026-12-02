"""Round-trip native trajectory records without changing the historical schema."""

import json

from .compatibility import native_symbol


class RecordCodec:
    @staticmethod
    def config_record(config):
        """Use the upstream credential-redacting codec at the integration boundary."""
        return native_symbol('flashrsi._records','_config_record')(config)

    @staticmethod
    def encode(trajectory):
        return native_symbol('flashrsi._records', '_trajectory_record')(trajectory)

    @staticmethod
    def decode(data, *, task):
        return native_symbol('flashrsi.core', 'Trajectory')(task=task, **data)

    def task_record(self, task):
        record = self.encode(self.decode({}, task=task))['task']
        return json.loads(json.dumps(record))
