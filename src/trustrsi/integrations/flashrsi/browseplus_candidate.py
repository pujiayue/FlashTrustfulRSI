"""Reuse verified BrowseComp-Plus source grades after a native interruption."""
from collections import deque
from hashlib import sha256
import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.integrations.flashrsi.runtime.responses import DeepSeekResponsesProvider, validate_response
from trustrsi.integrations.flashrsi.runtime.validation import isolated_candidate_error
from trustrsi.provider import write_json
from .browseplus import load_judge, SEARCH_LIMIT


def read(path):
    return json.loads(path.read_bytes())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _matches_codex_answer(response, output):
    validate_response(response)
    if any(item['type'] in ('function_call', 'custom_tool_call') for item in response['output']):
        return False
    answers = [part['text'] for item in response['output'] if item['type'] == 'message' and item['role'] == 'assistant'
               for part in item['content'] if part['type'] == 'output_text']
    return bool(answers) and '\n'.join(answers).strip() == output.strip()


class _BrowsePlusArchive:
    def __init__(self, source, manifest, *, worker_reply_rule=None):
        benchmark = create_benchmark(manifest['source'])
        tasks = {task.task_id: task for split in benchmark.load().values() for task in split}
        environment, = manifest['environments']
        require(environment['name'] == 'browseplus-native-bm25', 'Expected frozen BM25 environment')
        judge = load_judge(Path(environment['judge_source']))
        chat_endpoint = 'https://api.deepseek.com/chat/completions'
        judge_calls = tuple(settled(source, 'judge', chat_endpoint))
        judges = {reply['id']: (request, reply) for _, request, reply, *_ in judge_calls}
        require(len(judges) == len(judge_calls), 'Duplicate judge response identity')
        self.worker_reply_rule = worker_reply_rule
        if worker_reply_rule is None:
            self.auxiliary, self.additional_auxiliary = judge_calls, ()
            paid = tuple(settled(source, 'chat', chat_endpoint))
        else:
            # InvocationPrefix accounts for the verified Codex Responses separately.
            self.auxiliary, self.additional_auxiliary = (), judge_calls
            paid = tuple(settled(source, 'responses', DeepSeekResponsesProvider.endpoint))
        episodes = [(path, document['snapshot_id'], row)
                    for path in sorted((source/'trust/native/trajectories').glob('*.json'))
                    if 'trajectories' in (document := read(path))
                    for row in document['trajectories']]
        invocations = sorted((source/'invocations').glob('source-*'))
        graded = invocations[:-1] if worker_reply_rule is None else invocations
        require(bool(graded) and len(graded) == len(episodes), 'Source invocations do not match the graded episodes')
        self.counts, self.pending, self.proof = {}, deque(), []
        initial = read(source/'trust/initial.json')['id']
        initial_snapshot = native_adapter.snapshots.load_verified(source/'trust/initial.json', snapshot_id=initial)
        materialized = {name:sha256(file.content).hexdigest() for name,file in initial_snapshot.files.items()}
        for invocation, (trace, snapshot, row) in zip(graded, episodes, strict=True):
            inputs, process, result = map(read, (invocation/name for name in ('input.json','process.json','result.json')))
            document = result['document']
            task = tasks[row['task']['task_id']]
            calls = [call for call in paid if call[0].startswith(invocation.name + '-')]
            messages = row['messages']
            searches = messages[1 + len(document['messages']):-1]
            verdict = messages[-1]
            require(result['input_sha256'] == signature(inputs) and process['returncode'] == 0
                    and not process['wire_errors'] and process['inference_calls'] == len(calls) > 0
                    and [call[0] for call in calls] == [f'{invocation.name}-{i:04d}' for i in range(1,len(calls)+1)]
                    and inputs['snapshot_id'] == snapshot == initial
                    and inputs['original_prompt'] == task.question
                    and row['task'] == native_adapter.records.task_record(task)
                    and row['status'] == document['status'] == 'finished'
                    and row['output'] == document['output']
                    and document['usage'].get('trustrsi_materialized_files') == materialized
                    and messages[0]['snapshot_id'] == snapshot
                    and messages[1:1+len(document['messages'])] == document['messages']
                    and 0 < len(searches) <= SEARCH_LIMIT
                    and all(item['type'] == 'BrowsePlusSearch' for item in searches),
                    'Archived source differs from its exact task, native process or search receipts')
            if worker_reply_rule is not None:
                require(_matches_codex_answer(calls[-1][2], document['output']),
                        'Source answer differs from the original official Codex reply')
            request, reply = judges.pop(verdict['judge_response_id'])
            choice, = reply['choices']
            parsed = judge.parse_judge_response(choice['message']['content'])
            prompt = judge.create_judge_prompt(task.question, row['output'], benchmark.references[task.task_id]['answer'])
            require(request['messages'] == [{'role':'user','content':prompt}]
                    and choice['finish_reason'] == 'stop' and not parsed['parse_error']
                    and type(parsed['correct']) is bool and verdict['correct'] is parsed['correct']
                    and verdict['snapshot_id'] == snapshot
                    and row['usage']['benchmark_judge'] == reply['usage'],
                    'Archived independent judge does not match source output')
            native = native_adapter.records.decode({k:v for k,v in row.items() if k != 'task'}, task=task)
            graded, = benchmark.grade((native,))
            require(dict(graded.metrics) == row['metrics'], 'Native retrieval scores did not reproduce')
            self.counts[invocation.name] = len(calls)
            witnesses = [trace, *(invocation/name for name in ('input.json','process.json','result.json'))]
            receipts = [{'path':str(path), 'sha256':digest(path)} for path in witnesses]
            self.pending.append((snapshot, graded, receipts))
            self.proof.append({'invocation':invocation.name, 'task_id':task.task_id,
                               'scores':dict(graded.metrics), 'files':receipts})
        require(not judges, 'Unmatched independent judge receipts')
        if worker_reply_rule is None:
            self._verify_candidate_failure(source, invocations[-1], initial, paid)

    def _verify_candidate_failure(self, source, terminal, initial, paid):
        inputs, process, result = map(read, (terminal/name for name in ('input.json','process.json','result.json')))
        require(result['input_sha256'] == signature(inputs) and process['returncode'] == 0
                and isolated_candidate_error(result['document'], role='source', snapshot=inputs['snapshot_id'],
                    initial_snapshot=initial, calls=process['inference_calls'], wire_errors=process['wire_errors'])
                and not any(call[0].startswith(terminal.name+'-') for call in paid),
                'Terminal failure is not an isolated child-code error before inference')
        require(read(source/'status.json')['error'] == 'Native trajectory failed: '+result['document']['error_message'],
                'Terminal status does not match candidate failure')
        self.counts[terminal.name] = 0

    def confirm_paid_invocation(self, folder, process, count):
        require(count == self.counts.pop(folder.name, None) == process['inference_calls']
                and process['returncode'] == 0 and not process['wire_errors'], 'Source request counts changed')

    def bind(self, runtime):
        async def run(agent, task):
            if not self.pending:
                return await runtime(agent, task)
            snapshot, trajectory, receipts = self.pending[0]
            require(task == trajectory.task and agent.snapshot.id == snapshot,
                    'Replayed source task or snapshot changed')
            require(all(digest(Path(item['path'])) == item['sha256'] for item in receipts),
                    'Archived source receipt changed during replay')
            self.pending.popleft()
            return trajectory
        return run


class BrowsePlusCandidatePrefix(InvocationPrefix):
    """Authenticate source grades and replay successful Worker invocations unchanged."""
    binding_key = 'browseplus_candidate_prefix'
    harness = 'opencode'
    worker_reply_rule = None
    receipt_name = 'continued-browseplus-candidate.json'

    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding['directory']).resolve()
        manifest = read(source/'manifest.json')
        fields = {'directory', 'manifest_sha256', self.binding_key}
        if self.worker_reply_rule is not None:
            fields.add('worker_reply_repair')
        require(set(binding) == fields and binding[self.binding_key] is True
                and digest(source/'manifest.json') == binding['manifest_sha256']
                and manifest['source']['name'] == 'evoagentbench-browseplus-subset'
                and manifest['algorithm']['name'] == 'modular_rsi'
                and manifest['harness'] == self.harness and manifest['scope'] == 'development_only'
                and manifest['formal_data_used'] is False, 'Unsupported frozen source recovery')
        if self.worker_reply_rule is not None:
            correction = binding['worker_reply_repair']
            require(isinstance(correction, dict) and correction.get('rule') == self.worker_reply_rule,
                    'Expected the verified repeated worker analysis')
        self.archive = _BrowsePlusArchive(source, manifest, worker_reply_rule=self.worker_reply_rule)
        super().__init__(binding, recipe, image, upstream, archived_source=self.archive)
        require(not self.archive.counts, 'Not all source invocations were authenticated')

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def verify_history(self, directory):
        require(not self.archive.pending, 'Unconsumed source task receipts')
        super().verify_history(directory)
        write_json(directory/self.receipt_name, {
            'source':str(self.source), 'source_episodes':self.archive.proof,
            'reused_worker_invocations':len(self.used), 'scope':'development_only'})


class BrowsePlusAnalysisPrefix(BrowsePlusCandidatePrefix):
    """Restore original grades up to a terminal worker reply with duplicate JSON."""

    binding_key = 'browseplus_analysis_prefix'
    harness = 'codex'
    worker_reply_rule = 'identical_json_repeat'
    receipt_name = 'continued-browseplus-analysis.json'
