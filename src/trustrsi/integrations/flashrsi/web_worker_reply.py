"""Reuse judged public-web episodes before a sealed stateless worker repair."""
from collections import Counter, deque
from pathlib import Path
import re

from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json
from . import create_benchmark
from .library_source import read, require
from .web_source_archive import WebSourceArchive
from .web_research_receipts import replay_judge, verify_web_episode


def _ordered_web_judges(rows, benchmark):
    """Call 10 follows 9, not 1; preserve each original request and reply."""
    def position(row):
        match = re.fullmatch(re.escape(benchmark) + r'-([1-9][0-9]*)-judge-([1-9][0-9]*)', row[0])
        require(match is not None, 'Unexpected public-web judge invocation identity')
        return tuple(map(int, match.groups()))
    return tuple(sorted(rows, key=position))


class WebWorkerArchive(WebSourceArchive):
    async def prepare(self, source, manifest):
        transport, endpoint = {
            'claude_code': ('messages', 'https://api.deepseek.com/anthropic/v1/messages'),
            'codex': ('responses', 'https://api.deepseek.com/v1/responses'),
        }.get(manifest['harness'], ('chat', 'https://api.deepseek.com/chat/completions'))
        actors = tuple(settled(source, transport, endpoint))
        self.counts = Counter(name.rsplit('-', 1)[0] for name, *_ in actors if name.startswith('source-'))
        judges = _ordered_web_judges(
            settled(source, 'judge', 'https://api.deepseek.com/chat/completions'), manifest['source']['name'])
        self.auxiliary = judges if transport == 'chat' else ()
        self.additional_auxiliary = judges if transport != 'chat' else ()
        judge, unused = replay_judge(judges, manifest['budget']['per_call_output'])
        folders = sorted((source / 'invocations').glob('source-*'))
        traces = [(path, row) for path in sorted((source / 'trust/native/trajectories').glob('*.json'))
                  for row in read(path).get('trajectories', ())]
        require(folders and len(folders) == len(traces) and set(self.counts) == {p.name for p in folders},
                'All paid web source actors need complete independently graded rows')
        benchmark = create_benchmark(manifest['source'])
        tasks = {t.task_id: t for split, rows in benchmark.load().items()
                 if split in ('train', 'dev') for t in rows}
        self.ready, self.proofs = deque(), []
        for index, (folder, trace) in enumerate(zip(folders, traces, strict=True), 1):
            episode, proof = await verify_web_episode(
                source, benchmark, tasks, judge, index, folder, trace,
                self.counts[folder.name], miniagent=manifest['harness'] == 'miniagent')
            self.ready.append(episode)
            self.proofs.append(proof)
        require(not unused, 'All independent web judge replies must be consumed once')
        self.witnesses = {str(source / file): checksum for proof in self.proofs
                          for file, checksum in proof['witnesses'].items()}
        for path in source.glob('provider-*/deepseek-debug.sqlite3*'):
            if path.name.endswith(('.sqlite3', '-wal')):
                self.witnesses[str(path)] = digest(path)


class WebWorkerReplyPrefix(InvocationPrefix):
    binding_key = None
    repair_rule = None
    receipt_name = 'continued-web-worker.json'
    lossless = True

    @classmethod
    def worker_repair(cls, source, binding):
        return binding, {}

    @classmethod
    async def prepare(cls, binding, recipe, image, upstream):
        source = Path(binding['directory']).resolve()
        manifest = read(source / 'manifest.json')
        correction = binding.get('worker_reply_repair', {})
        require(set(binding) == {'directory', 'manifest_sha256', cls.binding_key, 'worker_reply_repair'}
                and binding[cls.binding_key] is True and digest(source / 'manifest.json') == binding['manifest_sha256']
                and manifest['scope'] == 'development_only' and manifest['formal_data_used'] is False
                and manifest['algorithm']['name'] == 'modular_rsi' and manifest['worker']['type'] == 'miniagent'
                and manifest['harness'] in ('miniagent', 'claude_code', 'codex', 'hermes', 'pi', 'opencode', 'openclaw')
                and manifest['source']['name'] in ('deepsearchqa', 'widesearch', 'browsecomp')
                and isinstance(correction, dict) and correction.keys() == {'invocation', 'rule'}
                and cls.repair_rule is not None and correction.get('rule') == cls.repair_rule
                and re.fullmatch(r'worker-[0-9]{6}', correction.get('invocation', '')),
                'Expected a sealed public-web worker reply matching its declared repair rule')
        instance = cls.__new__(cls)
        instance.archive = WebWorkerArchive()
        instance.archive.worker_reply_rule = cls.repair_rule
        await instance.archive.prepare(source, manifest)
        restore_binding, worker = cls.worker_repair(source, binding)
        InvocationPrefix.__init__(instance, restore_binding, recipe, image, upstream, archived_source=instance.archive, **worker)
        require(not instance.archive.counts, 'Unmatched paid web source actors')
        # The declared repair already handles its terminal worker. Keep original
        # prompts and avoid a second, automatic retry of the same step.
        instance.legacy_modular_contract = False
        return instance

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def verify_history(self, directory):
        require(not self.archive.ready, 'Original web source rows were not consumed')
        super().verify_history(directory)
        write_json(directory / self.receipt_name, dict(
            scope='development_only', source=str(self.source), source_episodes=self.archive.proofs,
            source_witnesses=self.archive.witnesses,
            **({'decision_values_changed': False} if self.lossless else {'fresh_worker_revision': True})))
