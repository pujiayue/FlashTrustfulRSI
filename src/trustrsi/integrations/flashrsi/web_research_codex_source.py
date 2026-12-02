"""Continue an ordinary web benchmark's second Codex source rollout from sealed evidence."""

from collections import deque
from dataclasses import replace
import json
from pathlib import Path
import re
import shlex
from types import SimpleNamespace

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.provider import write_json

from . import create_benchmark
from .library_source import read, require
from .runtime.codex_archive import CodexResponseArchive
from .runtime.public_search import PublicSearchTools
from .runtime.responses import DeepSeekResponsesProvider
from .web_research import archived_public_tools
from .web_research_receipts import replay_judge, verify_web_episode


_BRIDGE = '/workspace/environment/tool.py'
_INSPECTION = {
    "sed -n '1,240p' /workspace/environment/tool.py && "
    "find /workspace/environment -maxdepth 2 -type f -printf '%p\\n' | head -100",
    'cat /workspace/environment/catalog.json',
    f'python {_BRIDGE} --list',
    *(f'python {_BRIDGE} --describe {name}' for name in PublicSearchTools.schemas),
}


def _public_operations(archive):
    """Decode full directly observed public tool replies; reject other shell behavior."""
    items = archive.entries[-1][0]['input']
    calls = [row for row in items if row.get('type') in ('function_call','custom_tool_call')]
    replies = [row for row in items if row.get('type') == 'function_call_output']
    observed = {row['call_id']:row['output'] for row in replies}
    require(len(calls) == len(replies) == len(observed), 'Unmatched public shell observations')
    operations, seen_urls = [], set()
    for call in calls:
        require(call['type'] == 'function_call' and call['name'] == 'exec_command'
                and call['call_id'] in observed, 'Unexpected archived public tool call')
        args = json.loads(call['arguments'])
        command = args['cmd']
        require(args.get('sandbox_permissions') == 'use_default' and args.get('login') is False
                and args.get('tty') is False and args.get('workdir') == archive.original_task_root,
                'Public tool call changed the isolated execution boundary')
        if command in _INSPECTION:
            continue
        tokens = shlex.split(command)
        require(len(tokens) == 4 and tokens[:2] == ['python',_BRIDGE]
                and tokens[2] in PublicSearchTools.schemas and shlex.join(tokens) == command,
                'Archived request is outside the task public tool contract')
        tool, args = tokens[2], json.loads(tokens[3])
        body = re.split(r'(?:Final output|Output):\n',observed[call['call_id']],maxsplit=1)
        require(len(body) == 2, 'Expected the complete public result')
        result = json.loads(body[1])
        require(isinstance(result,dict), 'Expected a public result object')
        reached_limit = len(operations) >= 16
        if reached_limit:
            require(result == {'error':'Public lookup limit reached'}, 'Result exceeds the archived public lookup limit')
        if tool == 'public_search':
            require(set(args) == {'query'} and isinstance(args['query'],str), 'Invalid archived search query')
            seen_urls.update(hit['url'] for hit in result.get('matches',()))
        else:
            require(set(args) == {'url'} and isinstance(args['url'],str)
                    and (args['url'] in seen_urls or result == {'error':'ValueError'} or reached_limit),
                    'Archived result lacks an observed public search URL')
        operations.append(({'name':tool,'arguments':args},result,reached_limit))
    require(any(result.get('matches') for _,result,_ in operations), 'No original public discovery evidence')
    return operations


class _SecondSourceTarget:
    invocation = 'source-000001'

    def __init__(self, source, archive, inputs, operations):
        self.source = source
        self.archive = archive
        self.inputs = inputs
        self.operations = deque(operations)

    @property
    def used(self):
        return self.archive.position == len(self.archive.entries) and not self.operations

    def prepare_bundle(self, bundle):
        self.archive.pin_clock(bundle)

    def bind(self, output, payload, invoke):
        config = {**payload['config'],'source_dir':self.inputs['config']['source_dir']}
        require({**payload,'config':config} == self.inputs, 'Native public task or snapshot changed')
        return self.archive.bind_transport(output,invoke,source=self.source,
            resume_request=self._finish, runtime_invocation=self.invocation)

    def _finish(self, body):
        require(not self.operations, 'Public tool observations must be replayed before sending a new request')
        note = {'role':'user','content':[{'type':'input_text',
                'text':'Use the already retrieved public evidence and give the requested concise final answer.'}]}
        return {**body,'input':[*body['input'],note],'tool_choice':'none'}

    def tools(self, task):
        tools = PublicSearchTools(task)
        require(tools.identity == self.inputs['environment'], 'Archived public environment identity changed')

        def replay(body):
            require(self.operations and body == self.operations[0][0],
                    'Public lookup differs from the sealed request')
            request, result, reached_limit = self.operations.popleft()
            if not reached_limit:
                tools.records.append({'tool':request['name'],'arguments':request['arguments'],'result':result})
            return result

        tools.call = replay
        return tools


class WebResearchCodexSourcePrefix:
    """Regrade one finished baseline, then reuse observed search results before the missing reply."""

    @classmethod
    async def prepare(cls, binding, recipe, image, upstream):
        prefix = cls()
        run = prefix.source = Path(binding['directory']).resolve()
        manifest, status = run/'manifest.json', run/'status.json'
        old = read(manifest)
        require(digest(manifest) == binding['manifest_sha256'] and old['image'] == image
                and old['upstream_commit'] == upstream and old['harness'] == 'codex'
                and old['source']['name'] == 'browsecomp' and old['model'] == 'deepseek-flash'
                and old['scope'] == 'development_only' and old['formal_data_used'] is False
                and old['runs_formal_eval'] is False and not old.get('invocation_prefix')
                and not old.get('resume_from') and not (run/'trust/selection.json').exists()
                and read(status)['status'] == 'failed'
                and all(key == 'invocation_prefix' or value == old.get(key) for key,value in recipe.items()),
                'Expected an unchanged interrupted development BrowseComp source run')
        first, stopped = sorted((run/'invocations').iterdir())
        require((first.name,stopped.name) == ('source-000001','source-000002'),
                'Expected one completed baseline and its next interrupted source task')
        ledgers = {role:ledger_status(run/f'provider-{role}') for role in ('responses','judge','chat')}
        failed, = [call for call in ledgers['responses']['calls'] if call['state'] != 'success']
        require(not ledgers['chat']['calls'] and failed['call_id'].startswith(stopped.name + '-'),
                'Expected one failed Codex target response and no unbound workers')
        cap = old['budget']['per_call_output']
        archive = CodexResponseArchive(run,stopped.name,cap,rejected_call=failed['call_id'],
                                       rejection='max_output_tokens')
        target = tuple(settled(run,'responses',DeepSeekResponsesProvider.endpoint,
                               witnessed_rejection=failed['call_id']))
        first_count = sum(call[0].startswith(first.name + '-') for call in target)
        require(len(target) == first_count + len(archive.entries) - 1,
                'Archived target/model request coverage changed')
        input_record, process, document = (read(stopped/name) for name in ('input.json','process.json','result.json'))
        require(signature(input_record) == document['input_sha256'] and document['document']['status'] == 'error'
                and process['returncode'] == 0 and process['inference_calls'] == len(archive.entries)
                and process['wire_errors'] == [{'error_type':'TransportError','calls':len(archive.entries)}],
                'Native interruption receipt does not match the rejected output')
        benchmark = create_benchmark(old['source'])
        tasks = {task.task_id:task for split,pool in benchmark.load().items()
                 if split in ('train','dev') for task in pool}
        baseline, = (run/'trust/native/trajectories').glob('*.json')
        row, = read(baseline)['trajectories']
        judge, remaining = replay_judge(settled(run,'judge','https://api.deepseek.com/chat/completions'),cap)
        prefix.baseline, prefix.baseline_receipt = await verify_web_episode(
            run,benchmark,tasks,judge,1,first,(baseline,row),first_count,miniagent=False)
        require(not remaining, 'Unmatched baseline judge receipts')
        prefix.partial_target = _SecondSourceTarget(run,archive,input_record,_public_operations(archive))
        prefix.rejected = failed['call_id']
        prefix.usage = {
            'requests': sum(len(ledger['calls']) for ledger in ledgers.values()),
            'input_tokens': sum(ledger['accounted_input'] for ledger in ledgers.values()),
            'output_tokens': sum(ledger['accounted_output'] for ledger in ledgers.values()),
        }
        prefix.spent = settled_spend(run,prefix.usage['requests'])
        return prefix

    def remaining_budget(self, budget):
        return replace(budget, **{key:getattr(budget,key)-value for key,value in self.usage.items()})

    def worker_transport(self, provider):
        def invoke(protocol,body,request_id=None):
            require(self.partial_target.used, 'Unexpected worker request before the sealed source boundary')
            return provider.invoke(protocol,body,request_id=request_id)
        return SimpleNamespace(budget=provider.budget,invoke=invoke)

    def bind(self, runtime):
        async def execute(agent,task):
            if self.baseline is not None:
                snapshot, expected, trajectory = self.baseline
                require((agent.snapshot.id,task) == (snapshot,expected), 'Archived baseline task changed')
                self.baseline = None
                return trajectory
            if self.partial_target.used:
                return await runtime(agent,task)
            token = archived_public_tools.set(self.partial_target.tools)
            try:
                return await runtime(agent,task)
            finally:
                archived_public_tools.reset(token)
        return execute

    def verify_history(self, directory):
        require(self.baseline is None and self.partial_target.used, 'Archived native source prefix was not consumed')
        write_json(directory/'continued-web-codex-source.json', {
            'source': str(self.source), 'baseline': self.baseline_receipt,
            'replaced_request': self.rejected, 'reused_target_replies': len(self.partial_target.archive.entries)-1,
        })
