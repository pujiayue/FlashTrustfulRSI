"""Resume a native editor after independently replaying its completed web source."""
from collections import Counter, deque
from pathlib import Path
import re

from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json
from . import create_benchmark
from .library_source import read, require
from .web_research_receipts import replay_judge, verify_web_episode
from .web_source_archive import WebSourceArchive
from .web_worker_reply import WebWorkerArchive


class WebEditorArchive(WebSourceArchive):
    async def prepare(self, source, manifest, worker):
        folders = sorted((source / 'invocations').glob('source-*'))
        traces = [(path, row) for path in sorted((source / 'trust/native/trajectories').glob('*.json'))
                  for row in read(path).get('trajectories', ())]
        require(folders and len(folders) == len(traces), 'Every paid web source needs its original graded row')
        self.auxiliary = tuple(settled(source, 'judge', 'https://api.deepseek.com/chat/completions'))
        judge, remaining = replay_judge(self.auxiliary, manifest['budget']['per_call_output'])
        rejected = worker + '-' + f"{read(source / 'invocations' / worker / 'process.json')['inference_calls']:04d}"
        calls = tuple(settled(source, 'chat', 'https://api.deepseek.com/chat/completions', witnessed_rejection=rejected))
        self.counts = Counter(name.rsplit('-', 1)[0] for name, *_ in calls if name.startswith('source-'))
        require(set(self.counts) == {p.name for p in folders}, 'Unmatched paid web source invocations')
        benchmark = create_benchmark(manifest['source'])
        tasks = {t.task_id:t for split, rows in benchmark.load().items() if split in ('train', 'dev') for t in rows}
        self.ready = deque(); self.proofs = []
        for index, (folder, trace) in enumerate(zip(folders, traces, strict=True), 1):
            episode, proof = await verify_web_episode(source, benchmark, tasks, judge, index, folder, trace,
                                                      self.counts[folder.name], miniagent=manifest['harness'] == 'miniagent')
            self.ready.append(episode); self.proofs.append(proof)
        require(not remaining, 'All independent web judge replies must be consumed exactly once')
        inputs = read(source / 'invocations' / worker / 'input.json')
        self.editor_checkpoint_history = tuple(k for k in inputs['edit_inputs'] if k.startswith('history-'))
        self.witnesses = {str(source / file):checksum for proof in self.proofs for file,checksum in proof['witnesses'].items()}
        for path in source.glob('provider-*/deepseek-debug.sqlite3*'):
            if path.name.endswith(('.sqlite3', '-wal')):self.witnesses[str(path)] = digest(path)

class WebEditorPrefix(InvocationPrefix):
    @classmethod
    async def prepare(cls, binding, recipe, image, upstream):
        source = Path(binding['directory']).resolve(); manifest = read(source / 'manifest.json')
        worker = binding.get('editor_rejection', '')
        codex_editor = manifest.get('harness') == 'codex' and (
            manifest.get('algorithm', {}).get('name'), manifest.get('source', {}).get('name'), worker,
        ) == ('rrsi', 'browsecomp', 'worker-000007')
        require(set(binding) == {'directory', 'manifest_sha256', 'web_editor_prefix', 'editor_rejection'}
                and binding['web_editor_prefix'] is True and digest(source / 'manifest.json') == binding['manifest_sha256']
                and manifest['scope'] == 'development_only' and manifest['formal_data_used'] is False
                and (codex_editor or manifest['harness'] in ('miniagent', 'hermes', 'openclaw', 'opencode', 'pi'))
                and manifest['worker']['type'] == 'miniagent'
                and manifest['source']['name'] in ('deepsearchqa', 'widesearch', 'browsecomp')
                and re.fullmatch(r'worker-[0-9]{6}', worker), 'Expected a sealed public-research editor interruption')
        instance = cls.__new__(cls)
        if codex_editor:
            inputs = read(source / 'invocations' / worker / 'input.json')
            require(inputs['prompt'].startswith('[RRSI: propose]'), 'Expected the archived RRSI editor prompt')
            instance.archive = WebWorkerArchive()
            await instance.archive.prepare(source, manifest)
            instance.archive.codex_editor = True
            instance.archive.editor_checkpoint_history = tuple(
                name for name in inputs['edit_inputs']
                if re.fullmatch(r'rrsi-evidence-[a-z0-9_]+/(context\.json|current-diff\.txt)', name)
            )
        else:
            instance.archive = WebEditorArchive()
            await instance.archive.prepare(source, manifest, worker)
        InvocationPrefix.__init__(instance, binding, recipe, image, upstream, archived_source=instance.archive)
        require(not instance.archive.counts, 'Unmatched web source actor receipts')
        tail = instance.tails[worker]
        if tail.truncated and tail.long_write:
            tail.withhold_full_file_writes()
            instance.compact_new_edits = True
        if manifest['algorithm']['name'] == 'meta_harness':
            require(len(instance.archive.ready) == 1, 'Meta-Harness history rebasing requires one independently verified baseline')
            instance.tails[worker].meta_history_parent = instance.archive.ready[0][0]
        return instance

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def verify_history(self, directory):
        require(not self.archive.ready, 'Original web source rows were not consumed')
        super().verify_history(directory)
        write_json(directory / 'continued-web-editor.json', dict(scope='development_only', source=str(self.source),
                   source_episodes=self.archive.proofs, source_witnesses=self.archive.witnesses))
