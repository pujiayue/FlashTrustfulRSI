"""Common execution hooks for already verified public-web source episodes."""
from pathlib import Path

from trustrsi.evidence.provenance import digest
from .library_source import require


class WebSourceArchive:
    """Profiles prepare ready rows, request counts and immutable witnesses.

    This class only consumes that verified archive. A review archive and an
    editor archive can therefore share execution without inheriting each
    other's preparation or correction rules.
    """

    def confirm_paid_invocation(self, folder, process, count):
        require(count == self.counts.pop(folder.name, None) == process['inference_calls'] > 0
                and process['returncode'] == 0 and not process.get('wire_errors'),
                'Original web actor receipts changed')

    def bind(self, runtime):
        async def run(agent, task):
            if not self.ready:
                return await runtime(agent, task)
            snapshot, expected, row = self.ready[0]
            require(agent.snapshot.id == snapshot and task == expected, 'Native web source replay order changed')
            require(all(digest(Path(p)) == h for p, h in self.witnesses.items()), 'Web source evidence changed')
            self.ready.popleft()
            return row
        return run
